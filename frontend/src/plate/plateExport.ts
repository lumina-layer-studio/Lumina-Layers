import { apiErrorToVisibleMessage } from "../api/client";
import {
  convertGeneratePlate,
  convertPreview,
  mutateFreeColors,
  restoreEditorProject,
  uploadHeightmap,
} from "../api/converter";
import { closeSession } from "../api/session";
import {
  ModelingMode,
  type BackingOutput,
  type ColorReplacementItem,
  type ConvertGenerateRequest,
  type ExportMaterialSelection,
  type GenerateResponse,
  type PaletteEntry,
  type PlateObjectPlacementRequest,
} from "../api/types";
import { buildFullRecipe, buildRecipeAssets } from "../recipe/exportRecipe";
import { restoreConverterRecipe } from "../recipe/importRecipe";
import { CONVERTER_ERROR_KEYS, DEFAULT_STATE } from "../stores/converter";
import { materialSelectionFromExportError } from "../stores/converter/nativeMaterialSelection";
import {
  buildGenerateParams,
  buildMissingAutoReliefHeightMap,
  buildPreviewParams,
} from "../stores/converter/requests";
import { buildConversionSourceParams } from "../stores/converter/sources";
import type { ConverterState } from "../stores/converter/types";
import { DEFAULT_SETTINGS, type NozzleSize } from "../stores/settingsStore";
import { colorRemapToReplacementRegions } from "../utils/colorUtils";
import { normalizeResourceUrl } from "../utils/resourceUrl";
import { tRuntime } from "../i18n/runtime";
import { fitsPlate } from "./document";
import type {
  EditorInput,
  PlateEditorSnapshot,
  PlateExportRuntimeContext,
  PlateExportRuntimeSettings,
} from "./editorBridge";
import type { createProjectStore } from "./store";
import type { ObjectDocument, PlatePlan, TaskIdentity } from "./types";

export type ProjectStore = ReturnType<typeof createProjectStore>;

export interface PlateExportArtifact {
  downloadUrl: string;
  threemfDiskPath: string | null;
  preview3dUrl: string | null;
  warnings: string[];
  projectId: string;
  projectEpoch: number;
  plateSignature: string;
  objectGenerations: Record<string, number>;
}

export type PlateExportExecutionResult =
  | {
      status: "ok";
      response: GenerateResponse;
      artifact: PlateExportArtifact;
    }
  | {
      status: "material_selection_required";
      selection: ExportMaterialSelection;
      params: ConvertGenerateRequest;
    };

export type WorkbenchExportBlockReason =
  | "empty_plate"
  | "no_placed_objects"
  | "puzzle"
  | "large_format"
  | "model_surface"
  | "separate_backing_project"
  | "color_card"
  | "plate_batch_unsupported"
  | "locked_z_output_unsupported"
  | "locked_z_feature_unsupported";

export type DedicatedSingleWorkflow =
  | "standard"
  | "puzzle"
  | "large-format"
  | "model-surface"
  | "separate-backing-zip"
  | "color-card";

export interface WorkbenchExportLiveState {
  batchMode: boolean;
  puzzleEnabled: boolean;
  largeFormatEnabled: boolean;
  modelSurfaceEnabled: boolean;
  separate_backing: boolean;
  backingOutput: BackingOutput;
  backing_infill_density_percent: number;
  modeling_mode: ModelingMode;
  enable_relief: boolean;
  enable_cloisonne: boolean;
  enable_fridge_magnet: boolean;
  enable_coating: boolean;
  enable_outline: boolean;
  add_loop: boolean;
}

export interface WorkbenchExportPlanInput {
  inWorkbench: boolean;
  projectId: string | null;
  objects: readonly ObjectDocument[];
  plate: PlatePlan;
  activeObjectId: string | null;
  liveState: WorkbenchExportLiveState;
  hasActiveImage: boolean;
  sourceReady: boolean;
  batchReady: boolean;
  largeFormatModelSurfaceConflict: boolean;
}

export type WorkbenchExportPlan =
  | {
      kind: "plate";
      placedObjectIds: string[];
      usesLockedZPlan: boolean;
      largeFormatZip: false;
      canSubmit: boolean;
      warningMessage: null;
      message: null;
    }
  | {
      kind: "dedicated-single";
      workflow: DedicatedSingleWorkflow;
      targetObjectId: string | null;
      usesLockedZPlan: false;
      largeFormatZip: boolean;
      canSubmit: boolean;
      warningMessage: null;
      message: null;
    }
  | {
      kind: "batch";
      usesLockedZPlan: false;
      largeFormatZip: false;
      canSubmit: boolean;
      warningMessage: null;
      message: null;
    }
  | {
      kind: "blocked";
      reasonCode: WorkbenchExportBlockReason;
      usesLockedZPlan: boolean;
      largeFormatZip: false;
      canSubmit: boolean;
      warningMessage: string | null;
      message: string | null;
    };

export interface EffectiveObjectExportFlags {
  objectId: string;
  name: string;
  puzzleEnabled: boolean;
  largeFormatEnabled: boolean;
  modelSurfaceEnabled: boolean;
  modelingMode: ModelingMode;
  separateBacking: boolean;
  backingOutput: BackingOutput;
  backingInfillDensityPercent: number;
  enableRelief: boolean;
  enableCloisonne: boolean;
  enableFridgeMagnet: boolean;
  enableCoating: boolean;
  enableOutline: boolean;
  addLoop: boolean;
}

export interface PlateExportBlockingConflict {
  reasonCode: Exclude<WorkbenchExportBlockReason, "empty_plate" | "no_placed_objects">;
  message: string;
}

function createPlateOperationId(): string {
  return typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : `plate-op-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

export async function readEditorCheckpointTargetWidthMm(editorFile: File | null): Promise<number | null> {
  if (!editorFile) return null;
  try {
    const buffer = await editorFile.arrayBuffer();
    const bytes = new Uint8Array(buffer);
    let rawText: string;
    if (bytes.length >= 2 && bytes[0] === 0x1f && bytes[1] === 0x8b) {
      if (typeof DecompressionStream !== "function") return null;
      const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
      rawText = await new Response(stream).text();
    } else {
      rawText = new TextDecoder().decode(bytes);
    }
    const parsed = JSON.parse(rawText) as { binding?: { target_width_mm?: unknown } };
    const width = Number(parsed?.binding?.target_width_mm);
    return Number.isFinite(width) && width > 0 ? width : null;
  } catch {
    return null;
  }
}

function normalizePreviewPalette(palette: PaletteEntry[] | undefined): PaletteEntry[] {
  return (palette ?? []).map((entry) => ({
    ...entry,
    quantized_hex: entry.quantized_hex.replace(/^#/, ""),
    matched_hex: entry.matched_hex.replace(/^#/, ""),
  }));
}

function resolveSnapshotRuntimeContext(
  snapshot: PlateEditorSnapshot,
): PlateExportRuntimeContext {
  if (snapshot.runtimeContext) {
    return snapshot.runtimeContext;
  }
  return {
    settings: {
      printerModel: DEFAULT_SETTINGS.printerModel,
      slicerSoftware: DEFAULT_SETTINGS.slicerSoftware,
      nozzleSize: DEFAULT_SETTINGS.nozzleSize,
      deviceProfileId: DEFAULT_SETTINGS.deviceProfileId,
      buildPlateId: DEFAULT_SETTINGS.buildPlateId,
      custom3mfTemplateId: DEFAULT_SETTINGS.custom3mfTemplateId,
      svgPixelsPerMm: DEFAULT_SETTINGS.svgPixelsPerMm,
      materialDeltaE00Tolerance: DEFAULT_SETTINGS.materialDeltaE00Tolerance,
      enableBaseLayerHeightModifier: DEFAULT_SETTINGS.enableBaseLayerHeightModifier,
      enableWipeTowerAutoPlacement: DEFAULT_SETTINGS.enableWipeTowerAutoPlacement,
      enableSolverCacheGridSelection: DEFAULT_SETTINGS.enableSolverCacheGridSelection,
      solverCacheGridResolution: DEFAULT_SETTINGS.solverCacheGridResolution,
      enableSmoothVectorPreview: DEFAULT_SETTINGS.enableSmoothVectorPreview,
      theme: DEFAULT_SETTINGS.theme,
    },
    catalog: {
      lutListFull: [],
      legacyCatalogGroups: [],
      nativeBrandGroups: [],
      bedSizes: [],
    },
  };
}

function buildObjectRequestSettings(
  input: EditorInput,
  frozenSettings: PlateExportRuntimeSettings,
): PlateExportRuntimeSettings {
  const { recipe } = input;
  return {
    ...frozenSettings,
    printerModel: recipe.device.printer_id || frozenSettings.printerModel,
    slicerSoftware: recipe.device.slicer || frozenSettings.slicerSoftware,
    nozzleSize: (recipe.device.nozzle_size as NozzleSize) || frozenSettings.nozzleSize,
    deviceProfileId: recipe.device.device_profile_id ?? "",
    buildPlateId: recipe.device.build_plate_id ?? "",
    custom3mfTemplateId: recipe.device.custom_3mf_template_id ?? null,
    svgPixelsPerMm:
      typeof recipe.base.svg_pixels_per_mm === "number"
        ? recipe.base.svg_pixels_per_mm
        : frozenSettings.svgPixelsPerMm,
    materialDeltaE00Tolerance:
      typeof recipe.source?.material_delta_e00_tolerance === "number"
        ? recipe.source.material_delta_e00_tolerance
        : frozenSettings.materialDeltaE00Tolerance,
    enableBaseLayerHeightModifier:
      typeof recipe.device.enable_base_layer_height_modifier === "boolean"
        ? recipe.device.enable_base_layer_height_modifier
        : frozenSettings.enableBaseLayerHeightModifier,
    enableWipeTowerAutoPlacement:
      typeof recipe.device.enable_wipe_tower_auto_placement === "boolean"
        ? recipe.device.enable_wipe_tower_auto_placement
        : frozenSettings.enableWipeTowerAutoPlacement,
  };
}

async function prepareObjectPlacementRequest(
  object: ObjectDocument,
  input: EditorInput,
  runtimeContext: PlateExportRuntimeContext,
  plateZBoundariesUm: number[],
  _plateMaterialSlots: PlatePlan["materialSlots"],
  sessionIds: string[],
): Promise<PlateObjectPlacementRequest> {
  const requestSettings = buildObjectRequestSettings(input, runtimeContext.settings);
  const fullSettings = { ...DEFAULT_SETTINGS, ...requestSettings } as import("../stores/settingsStore").SettingsState;

  const assets = await buildRecipeAssets(input.workingFile, input.heightmapFile, input.editorFile);
  const fullRecipe = await buildFullRecipe(
    input.recipe,
    {
      width: 1,
      height: 1,
      mime_type: "image/png",
    },
    assets,
    input.workshopSource,
  );
  const lutListFull = [...runtimeContext.catalog.lutListFull];
  const restored = restoreConverterRecipe(fullRecipe, lutListFull);

  let objectState: ConverterState = {
    ...DEFAULT_STATE,
    ...restored.state,
    lutListFull,
    legacyCatalogGroups: [...runtimeContext.catalog.legacyCatalogGroups],
    nativeBrandGroups: [...runtimeContext.catalog.nativeBrandGroups],
    bedSizes: [...runtimeContext.catalog.bedSizes],
    imageFile: restored.assetFile,
    heightmapFile: restored.heightmapFile,
    target_width_mm: object.transform.widthMm,
    target_height_mm: object.transform.heightMm,
  };

  const sourceParams = buildConversionSourceParams(objectState, fullSettings);
  if (!sourceParams) {
    throw new Error(`Object "${object.name}" does not have a valid color source configured`);
  }

  const checkpointTargetWidthMm = await readEditorCheckpointTargetWidthMm(input.editorFile);
  const previewWidthMm = checkpointTargetWidthMm ?? object.transform.widthMm;
  const remapRegions = colorRemapToReplacementRegions(objectState.colorRemapMap, objectState.palette);
  const previewReplacementRegions: ColorReplacementItem[] = input.editorFile
    ? []
    : [...objectState.replacement_regions, ...remapRegions];

  const previewParams = buildPreviewParams(
    { ...objectState, target_width_mm: previewWidthMm },
    fullSettings,
    sourceParams,
    previewReplacementRegions,
  );
  const previewResponse = await convertPreview(restored.assetFile, previewParams);
  sessionIds.push(previewResponse.session_id);

  const normalizedPalette = normalizePreviewPalette(previewResponse.palette);
  let confirmedEditorContentRevision: number | undefined =
    typeof previewResponse.editor_content_revision === "number"
      ? previewResponse.editor_content_revision
      : undefined;
  let confirmedSelectionRevision: number | undefined;

  objectState = {
    ...objectState,
    sessionId: previewResponse.session_id,
    palette: normalizedPalette,
    materialDynamicRecipes: previewResponse.material_dynamic_recipes ?? objectState.materialDynamicRecipes,
  };

  if (input.editorFile) {
    const restoredCommit = await restoreEditorProject(
      previewResponse.session_id,
      input.editorFile,
      createPlateOperationId(),
    );
    if (restoredCommit.status !== "committed" || !restoredCommit.result?.preview_url) {
      throw new Error(`Failed to restore confirmed edits for object "${object.name}"`);
    }
    confirmedEditorContentRevision = restoredCommit.editor_content_revision;
    if (typeof restoredCommit.selection_revision === "number") {
      confirmedSelectionRevision = restoredCommit.selection_revision;
    }
    const commitResult = restoredCommit.result;
    objectState = {
      ...objectState,
      replacement_regions: commitResult.replacement_regions ?? objectState.replacement_regions,
      recipe_overrides: commitResult.recipe_overrides ?? objectState.recipe_overrides,
      regionReplacementCount:
        commitResult.region_replacement_count ??
        (commitResult.replacement_regions?.length ?? objectState.regionReplacementCount),
      color_layers: commitResult.color_layers ?? objectState.color_layers,
      layer_height_mm: commitResult.layer_height_mm ?? objectState.layer_height_mm,
      free_color_set: commitResult.free_color_set
        ? new Set(commitResult.free_color_set.map((hex) => hex.replace(/^#/, "")))
        : objectState.free_color_set,
      materialDynamicRecipes:
        commitResult.material_dynamic_recipes ?? objectState.materialDynamicRecipes,
    };
  } else if (objectState.free_color_set.size > 0) {
    const freeRes = await mutateFreeColors(
      previewResponse.session_id,
      "replace",
      Array.from(objectState.free_color_set).map((hex) => `#${hex.replace(/^#/, "")}`),
      createPlateOperationId(),
    );
    if (typeof freeRes.editor_content_revision === "number") {
      confirmedEditorContentRevision = freeRes.editor_content_revision;
    }
  }

  if (objectState.enable_relief && objectState.autoHeightMode === "use-heightmap") {
    if (!restored.heightmapFile) {
      throw new Error(tRuntime(CONVERTER_ERROR_KEYS.heightmapUploadRequired));
    }
    const hmResponse = await uploadHeightmap(
      restored.heightmapFile,
      previewResponse.session_id,
      objectState.heightmap_max_height,
    );
    objectState = {
      ...objectState,
      color_height_map: hmResponse.color_height_map ?? objectState.color_height_map,
    };
  } else {
    const autoReliefMap = buildMissingAutoReliefHeightMap(objectState, normalizedPalette);
    if (autoReliefMap) {
      objectState = {
        ...objectState,
        color_height_map: autoReliefMap,
      };
    }
  }
  if (objectState.enable_relief && Object.keys(objectState.color_height_map).length === 0) {
    throw new Error(
      objectState.autoHeightMode === "use-heightmap"
        ? tRuntime(CONVERTER_ERROR_KEYS.heightmapUploadRequired)
        : "请先设置颜色高度映射后再生成",
    );
  }

  const mergedReplacements: ColorReplacementItem[] = [
    ...objectState.replacement_regions,
    ...colorRemapToReplacementRegions(objectState.colorRemapMap, objectState.palette),
  ];

  const generateParams = buildGenerateParams(
    {
      ...objectState,
      target_width_mm: object.transform.widthMm,
      selectionDocument:
        confirmedSelectionRevision !== undefined
          ? {
              selection_revision: confirmedSelectionRevision,
              content_revision: confirmedEditorContentRevision ?? 0,
              selected_pixel_count: 0,
              selected_component_count: 0,
              selected_color_hexes: [],
              region_ids: [],
              components: [],
              contours: [],
              can_undo: false,
              can_redo: false,
              editor_content_revision: confirmedEditorContentRevision ?? null,
            }
          : objectState.selectionDocument,
    },
    fullSettings,
    sourceParams,
    mergedReplacements.length > 0 ? mergedReplacements : undefined,
    confirmedEditorContentRevision,
  );

  const params: ConvertGenerateRequest = {
    ...generateParams,
    ...(plateZBoundariesUm.length > 0
      ? { plate_z_boundaries_um: [...plateZBoundariesUm] }
      : {}),
  };

  return {
    object_id: object.id,
    name: object.name,
    session_id: previewResponse.session_id,
    x_mm: object.transform.xMm,
    y_mm: object.transform.yMm,
    width_mm: object.transform.widthMm,
    height_mm: object.transform.heightMm,
    rotation_deg: object.transform.rotationDeg,
    params,
  };
}

export function serializePlateSignature(snapshotOrDoc: {
  plate: PlateEditorSnapshot["document"]["plate"];
  objects: ObjectDocument[];
}): string {
  const placed = snapshotOrDoc.objects
    .filter((object) => object.placement === "plate")
    .map((object) => ({
      id: object.id,
      name: object.name,
      sourceId: object.sourceId,
      workingImage: object.workingImage,
      transform: object.transform,
      outline: object.outline,
      converterSettings: object.converterSettings,
      editorCheckpointAssetId: object.editorCheckpointAssetId,
    }));
  return JSON.stringify({
    plate: snapshotOrDoc.plate,
    placed,
  });
}

export function isPlateExportArtifactCurrent(
  artifact: PlateExportArtifact | null,
  project: ProjectStore,
): boolean {
  if (!artifact) return false;
  const { document, projectEpoch } = project.getState();
  if (document.id !== artifact.projectId || projectEpoch !== artifact.projectEpoch) {
    return false;
  }
  return serializePlateSignature(document) === artifact.plateSignature;
}

export function findPlatePuzzleConflictNames(
  objects: readonly ObjectDocument[],
): string[] {
  return objects
    .filter((object) => Boolean(object.converterSettings?.features?.puzzle?.puzzle_enabled))
    .map((object) => object.name);
}

export function formatPlatePuzzleUnsupportedError(
  names: readonly string[],
  usesLockedZPlan = false,
): string {
  const joined = names.join(", ");
  return tRuntime(usesLockedZPlan ? "project_plate_z_puzzle_unsupported" : "project_plate_puzzle_unsupported")
    .replace("{names}", joined);
}

function hasPlateConfiguredSource(plate: PlatePlan): boolean {
  const settings = plate.converterSettings;
  if (!settings) return false;
  const sourceVersion = settings.source?.source_version ?? "legacy";
  if (sourceVersion === "material") {
    return (settings.source?.selected_material_dir_names?.length ?? 0) > 0;
  }
  if (sourceVersion === "native") {
    return (
      Boolean(settings.source?.selected_native_brand_key) &&
      (settings.source?.selected_native_db_names?.length ?? 0) > 0
    );
  }
  return Boolean(settings.base?.lut?.name);
}

function resolveEffectiveObjectExportFlags(
  object: ObjectDocument,
  plate: PlatePlan,
  _projectId: string | null,
  activeObjectId: string | null,
  liveState: WorkbenchExportLiveState,
): EffectiveObjectExportFlags {
  const isActive = activeObjectId === object.id;
  const features = object.converterSettings?.features;
  const localGeometry = object.converterSettings?.geometry;

  const puzzleEnabled = isActive
    ? liveState.puzzleEnabled
    : Boolean(features?.puzzle?.puzzle_enabled);

  const enableRelief = isActive
    ? liveState.enable_relief
    : Boolean(features?.relief?.enable_relief);

  const enableCloisonne = isActive
    ? liveState.enable_cloisonne
    : Boolean(features?.cloisonne?.enable_cloisonne);

  const separateBacking = liveState.separate_backing;
  const backingOutput: BackingOutput = liveState.backingOutput;
  const backingInfillDensityPercent = liveState.backing_infill_density_percent;

  return {
    objectId: object.id,
    name: object.name,
    puzzleEnabled,
    largeFormatEnabled: isActive
      ? liveState.largeFormatEnabled
      : Boolean(features?.large_format?.large_format_enabled),
    modelSurfaceEnabled: isActive ? liveState.modelSurfaceEnabled : false,
    modelingMode: isActive
      ? liveState.modeling_mode
      : ((object.converterSettings?.base?.modeling_mode as ModelingMode | undefined) ??
          ModelingMode.HIGH_FIDELITY),
    separateBacking,
    backingOutput,
    backingInfillDensityPercent,
    enableRelief,
    enableCloisonne,
    enableFridgeMagnet: isActive
      ? liveState.enable_fridge_magnet
      : Boolean(features?.fridge_magnet?.enable_fridge_magnet),
    enableCoating: Boolean(
      liveState.enable_coating
        ?? plate.converterSettings?.coating?.enable_coating
        ?? features?.coating?.enable_coating,
    ),
    enableOutline: isActive ? liveState.enable_outline : Boolean(object.outline.enabled || object.outline.innerEnabled),
    addLoop: isActive ? liveState.add_loop : Boolean(localGeometry?.add_loop),
  };
}

function effectiveFlagsFromSnapshotItem(
  object: ObjectDocument,
  input: EditorInput,
): EffectiveObjectExportFlags {
  const { recipe } = input;
  return {
    objectId: object.id,
    name: object.name,
    puzzleEnabled: Boolean(recipe.puzzle?.puzzle_enabled),
    largeFormatEnabled: Boolean(recipe.large_format?.large_format_enabled),
    modelSurfaceEnabled: false,
    modelingMode:
      (recipe.base?.modeling_mode as ModelingMode | undefined) ?? ModelingMode.HIGH_FIDELITY,
    separateBacking: Boolean(recipe.geometry?.separate_backing),
    backingOutput: recipe.geometry?.backing_output ?? "same_project",
    backingInfillDensityPercent: recipe.geometry?.backing_infill_density_percent ?? 100,
    enableRelief: Boolean(recipe.relief?.enable_relief),
    enableCloisonne: Boolean(recipe.cloisonne?.enable_cloisonne),
    enableFridgeMagnet: Boolean(recipe.fridge_magnet?.enable_fridge_magnet),
    enableCoating: Boolean(recipe.coating?.enable_coating),
    enableOutline: Boolean((recipe.outline?.enable_outline ?? object.outline.enabled) || (recipe.outline?.enable_inner_outline ?? object.outline.innerEnabled)),
    addLoop: Boolean(recipe.geometry?.add_loop),
  };
}

export function findPlateExportBlockingConflict(
  objects: readonly EffectiveObjectExportFlags[],
  usesLockedZPlan: boolean,
): PlateExportBlockingConflict | null {
  if (objects.length === 0) return null;

  const puzzleNames = objects.filter((item) => item.puzzleEnabled).map((item) => item.name);
  if (puzzleNames.length > 0) {
    return {
      reasonCode: "puzzle",
      message: formatPlatePuzzleUnsupportedError(puzzleNames, usesLockedZPlan),
    };
  }

  const largeFormatNames = objects
    .filter((item) => item.largeFormatEnabled)
    .map((item) => item.name);
  if (largeFormatNames.length > 0) {
    return {
      reasonCode: "large_format",
      message:
        usesLockedZPlan && objects.length === 1
          ? tRuntime("project_plate_z_output_unsupported")
          : tRuntime("project_plate_large_format_unsupported").replace(
              "{names}",
              largeFormatNames.join(", "),
            ),
    };
  }

  const modelSurfaceNames = objects
    .filter((item) => item.modelSurfaceEnabled)
    .map((item) => item.name);
  if (modelSurfaceNames.length > 0) {
    return {
      reasonCode: "model_surface",
      message:
        usesLockedZPlan && objects.length === 1
          ? tRuntime("project_plate_z_output_unsupported")
          : tRuntime("project_plate_model_surface_unsupported").replace(
              "{names}",
              modelSurfaceNames.join(", "),
            ),
    };
  }

  if (objects.some((item) => item.separateBacking && item.backingOutput === "separate_project")) {
    return {
      reasonCode: "separate_backing_project",
      message: tRuntime("project_plate_separate_backing_output_unsupported"),
    };
  }

  const colorCardNames = objects
    .filter((item) => item.modelingMode === ModelingMode.COLOR_CARD)
    .map((item) => item.name);
  if (colorCardNames.length > 0) {
    return {
      reasonCode: "color_card",
      message: tRuntime("project_plate_color_card_unsupported").replace(
        "{names}",
        colorCardNames.join(", "),
      ),
    };
  }

  if (usesLockedZPlan) {
    const offendingNames: string[] = [];
    const offendingFeatures = new Set<string>();
    for (const item of objects) {
      const features: string[] = [];
      if (item.enableRelief) features.push(tRuntime("project_plate_z_feature_relief"));
      if (item.enableCloisonne) features.push(tRuntime("project_plate_z_feature_cloisonne"));
      if (item.enableFridgeMagnet) {
        features.push(tRuntime("project_plate_z_feature_fridge_magnet"));
      }
      if (item.enableCoating) features.push(tRuntime("project_plate_z_feature_coating"));
      if (item.enableOutline) features.push(tRuntime("project_plate_z_feature_outline"));
      if (item.addLoop) features.push(tRuntime("project_plate_z_feature_loop"));
      if (item.separateBacking) {
        features.push(tRuntime("project_plate_z_feature_separate_backing"));
      }
      if (item.backingInfillDensityPercent !== 100) {
        features.push(tRuntime("project_plate_z_feature_sparse_infill"));
      }
      if (features.length > 0) {
        offendingNames.push(item.name);
        for (const label of features) offendingFeatures.add(label);
      }
    }
    if (offendingNames.length > 0) {
      return {
        reasonCode: "locked_z_feature_unsupported",
        message: tRuntime("project_plate_z_features_unsupported")
          .replace("{names}", offendingNames.join(", "))
          .replace("{features}", Array.from(offendingFeatures).join(", ")),
      };
    }
  }

  return null;
}

function inferDedicatedSingleWorkflow(
  flags: Pick<
    EffectiveObjectExportFlags,
    | "puzzleEnabled"
    | "largeFormatEnabled"
    | "modelSurfaceEnabled"
    | "separateBacking"
    | "backingOutput"
    | "modelingMode"
  >,
): DedicatedSingleWorkflow | null {
  if (flags.puzzleEnabled) return "puzzle";
  if (flags.largeFormatEnabled) return "large-format";
  if (flags.modelSurfaceEnabled) return "model-surface";
  if (flags.separateBacking && flags.backingOutput === "separate_project") {
    return "separate-backing-zip";
  }
  if (flags.modelingMode === ModelingMode.COLOR_CARD) return "color-card";
  return null;
}

/**
 * Pure unified workbench export planner shared by ActionBar and StudioWorkspacePage.
 * Routes all regular 1..N placed-object exports (both Auto-Z and Locked-Z) through
 * `/api/convert/generate-plate`, preserving dedicated single-object flows only for
 * isolated Auto-Z special workflows and blocking incompatible combinations pre-flight.
 */
export function resolveWorkbenchExportPlan(
  input: WorkbenchExportPlanInput,
): WorkbenchExportPlan {
  const {
    inWorkbench,
    projectId,
    objects,
    plate,
    activeObjectId,
    liveState,
    hasActiveImage,
    sourceReady,
    batchReady,
    largeFormatModelSurfaceConflict,
  } = input;

  // Legacy WidgetWorkspace (non-workbench ActionBar): preserve standalone behavior.
  if (!inWorkbench) {
    if (liveState.batchMode) {
      return {
        kind: "batch",
        usesLockedZPlan: false,
        largeFormatZip: false,
        canSubmit: batchReady,
        warningMessage: null,
        message: null,
      };
    }
    const workflow =
      inferDedicatedSingleWorkflow({
        puzzleEnabled: liveState.puzzleEnabled,
        largeFormatEnabled: liveState.largeFormatEnabled,
        modelSurfaceEnabled: liveState.modelSurfaceEnabled,
        separateBacking: liveState.separate_backing,
        backingOutput: liveState.backingOutput,
        modelingMode: liveState.modeling_mode,
      }) ?? "standard";
    const largeFormatZip =
      liveState.largeFormatEnabled ||
      (liveState.separate_backing && liveState.backingOutput === "separate_project");
    return {
      kind: "dedicated-single",
      workflow,
      targetObjectId: null,
      usesLockedZPlan: false,
      largeFormatZip,
      canSubmit: hasActiveImage && sourceReady && !largeFormatModelSurfaceConflict,
      warningMessage: null,
      message: null,
    };
  }

  const placedObjects = objects.filter((object) => object.placement === "plate");
  const usesLockedZPlan = plate.zBoundariesUm.length > 0;

  // Empty project (no imported objects yet)
  if (objects.length === 0) {
    if (liveState.batchMode) {
      if (usesLockedZPlan) {
        const msg = tRuntime("project_plate_z_output_unsupported");
        return {
          kind: "blocked",
          reasonCode: "locked_z_output_unsupported",
          usesLockedZPlan: true,
          largeFormatZip: false,
          canSubmit: true,
          warningMessage: msg,
          message: msg,
        };
      }
      return {
        kind: "batch",
        usesLockedZPlan: false,
        largeFormatZip: false,
        canSubmit: batchReady,
        warningMessage: null,
        message: null,
      };
    }
    if (!hasActiveImage) {
      return {
        kind: "blocked",
        reasonCode: "empty_plate",
        usesLockedZPlan,
        largeFormatZip: false,
        canSubmit: false,
        warningMessage: null,
        message: null,
      };
    }
    const syntheticFlags: EffectiveObjectExportFlags = {
      objectId: "__unadopted__",
      name: "",
      puzzleEnabled: liveState.puzzleEnabled,
      largeFormatEnabled: liveState.largeFormatEnabled,
      modelSurfaceEnabled: liveState.modelSurfaceEnabled,
      modelingMode: liveState.modeling_mode,
      separateBacking: liveState.separate_backing,
      backingOutput: liveState.backingOutput,
      backingInfillDensityPercent: liveState.backing_infill_density_percent,
      enableRelief: liveState.enable_relief,
      enableCloisonne: liveState.enable_cloisonne,
      enableFridgeMagnet: liveState.enable_fridge_magnet,
      enableCoating: liveState.enable_coating,
      enableOutline: liveState.enable_outline,
      addLoop: liveState.add_loop,
    };
    if (usesLockedZPlan) {
      const conflict = findPlateExportBlockingConflict([syntheticFlags], true);
      if (conflict) {
        return {
          kind: "blocked",
          reasonCode: conflict.reasonCode,
          usesLockedZPlan: true,
          largeFormatZip: false,
          canSubmit: true,
          warningMessage: conflict.message,
          message: conflict.message,
        };
      }
      return {
        kind: "plate",
        placedObjectIds: [],
        usesLockedZPlan: true,
        largeFormatZip: false,
        canSubmit: sourceReady,
        warningMessage: null,
        message: null,
      };
    }
    const dedicated = inferDedicatedSingleWorkflow(syntheticFlags);
    if (dedicated) {
      return {
        kind: "dedicated-single",
        workflow: dedicated,
        targetObjectId: null,
        usesLockedZPlan: false,
        largeFormatZip:
          dedicated === "large-format" || dedicated === "separate-backing-zip",
        canSubmit: sourceReady && !largeFormatModelSurfaceConflict,
        warningMessage: null,
        message: null,
      };
    }
    return {
      kind: "plate",
      placedObjectIds: [],
      usesLockedZPlan: false,
      largeFormatZip: false,
      canSubmit: sourceReady,
      warningMessage: null,
      message: null,
    };
  }

  // Project has objects, but 0 are placed on the build plate (all pending):
  // Never silently export a pending object.
  if (placedObjects.length === 0) {
    if (liveState.batchMode) {
      if (usesLockedZPlan) {
        const msg = tRuntime("project_plate_z_output_unsupported");
        return {
          kind: "blocked",
          reasonCode: "locked_z_output_unsupported",
          usesLockedZPlan: true,
          largeFormatZip: false,
          canSubmit: true,
          warningMessage: msg,
          message: msg,
        };
      }
      return {
        kind: "batch",
        usesLockedZPlan: false,
        largeFormatZip: false,
        canSubmit: batchReady,
        warningMessage: null,
        message: null,
      };
    }
    const msg = tRuntime("project_plate_no_placed_objects");
    return {
      kind: "blocked",
      reasonCode: "no_placed_objects",
      usesLockedZPlan,
      largeFormatZip: false,
      canSubmit: true,
      warningMessage: msg,
      message: msg,
    };
  }

  // >= 1 placed object(s) on plate.
  if (liveState.batchMode) {
    if (usesLockedZPlan) {
      const msg = tRuntime("project_plate_z_output_unsupported");
      return {
        kind: "blocked",
        reasonCode: "locked_z_output_unsupported",
        usesLockedZPlan: true,
        largeFormatZip: false,
        canSubmit: true,
        warningMessage: msg,
        message: msg,
      };
    }
    if (placedObjects.length > 1) {
      const msg = tRuntime("project_plate_batch_unsupported");
      return {
        kind: "blocked",
        reasonCode: "plate_batch_unsupported",
        usesLockedZPlan: false,
        largeFormatZip: false,
        canSubmit: true,
        warningMessage: msg,
        message: msg,
      };
    }
    return {
      kind: "batch",
      usesLockedZPlan: false,
      largeFormatZip: false,
      canSubmit: batchReady,
      warningMessage: null,
      message: null,
    };
  }

  const effectivePlaced = placedObjects.map((object) =>
    resolveEffectiveObjectExportFlags(object, plate, projectId, activeObjectId, liveState),
  );
  const plateSourceReady =
    activeObjectId !== null ? sourceReady : sourceReady || hasPlateConfiguredSource(plate);

  // Isolated single placed object in Auto-Z may stay on its dedicated special workflow
  // ONLY when that placed object itself has the special workflow enabled.
  if (placedObjects.length === 1 && !usesLockedZPlan) {
    const only = effectivePlaced[0];
    if (only.largeFormatEnabled && only.modelSurfaceEnabled) {
      return {
        kind: "dedicated-single",
        workflow: "large-format",
        targetObjectId: only.objectId,
        usesLockedZPlan: false,
        largeFormatZip: true,
        canSubmit: false,
        warningMessage: null,
        message: null,
      };
    }
    const dedicated = inferDedicatedSingleWorkflow(only);
    if (dedicated) {
      return {
        kind: "dedicated-single",
        workflow: dedicated,
        targetObjectId: only.objectId,
        usesLockedZPlan: false,
        largeFormatZip:
          dedicated === "large-format" || dedicated === "separate-backing-zip",
        canSubmit: plateSourceReady,
        warningMessage: null,
        message: null,
      };
    }
    return {
      kind: "plate",
      placedObjectIds: [only.objectId],
      usesLockedZPlan: false,
      largeFormatZip: false,
      canSubmit: plateSourceReady,
      warningMessage: null,
      message: null,
    };
  }

  // Multi-object (>= 2 placed) OR Locked Z (1..N placed): must pass whole-plate preflight.
  const conflict = findPlateExportBlockingConflict(effectivePlaced, usesLockedZPlan);
  if (conflict) {
    return {
      kind: "blocked",
      reasonCode: conflict.reasonCode,
      usesLockedZPlan,
      largeFormatZip: false,
      canSubmit: true,
      warningMessage: conflict.message,
      message: conflict.message,
    };
  }

  return {
    kind: "plate",
    placedObjectIds: placedObjects.map((object) => object.id),
    usesLockedZPlan,
    largeFormatZip: false,
    canSubmit: plateSourceReady,
    warningMessage: null,
    message: null,
  };
}

/**
 * Execute whole-plate multi-object generation from a confirmed PlateEditorSnapshot.
 * Each placed object runs in an isolated preview session that is always closed on exit.
 */
export async function executePlateExport(
  snapshot: PlateEditorSnapshot,
  project: ProjectStore,
): Promise<PlateExportExecutionResult> {
  if (snapshot.objects.length === 0) {
    throw new Error(tRuntime("project_plate_no_placed_objects"));
  }

  const runtimeContext = resolveSnapshotRuntimeContext(snapshot);
  const resolvedObjects: Array<{
    object: ObjectDocument;
    generation: number;
    input: EditorInput;
  }> = [];

  for (const item of snapshot.objects) {
    const object = snapshot.document.objects.find((entry) => entry.id === item.objectId);
    if (!object) {
      throw new Error(`Placed object "${item.objectId}" no longer exists in the project`);
    }
    if (!fitsPlate(object, snapshot.document.plate)) {
      throw new Error(`Object "${object.name}" exceeds the build plate boundary`);
    }
    resolvedObjects.push({
      object,
      generation: item.generation,
      input: item.input,
    });
  }

  const plateZBoundariesUm = snapshot.document.plate.zBoundariesUm;
  const conflict = findPlateExportBlockingConflict(
    resolvedObjects.map(({ object, input }) => effectiveFlagsFromSnapshotItem(object, input)),
    plateZBoundariesUm.length > 0,
  );
  if (conflict) {
    throw new Error(conflict.message);
  }

  // Pre-validate relief heightmap requirement before opening any preview sessions.
  for (const { input } of resolvedObjects) {
    if (
      input.recipe.relief?.enable_relief &&
      input.recipe.relief?.auto_height_mode === "use-heightmap" &&
      !input.heightmapFile
    ) {
      throw new Error(tRuntime(CONVERTER_ERROR_KEYS.heightmapUploadRequired));
    }
  }

  const activeTasks: TaskIdentity[] = [];
  for (const { object } of resolvedObjects) {
    activeTasks.push(project.getState().beginTask(object.id));
  }

  const sessionIds: string[] = [];
  const placements: PlateObjectPlacementRequest[] = [];
  try {
    for (const { object, input } of resolvedObjects) {
      const placement = await prepareObjectPlacementRequest(
        object,
        input,
        runtimeContext,
        plateZBoundariesUm,
        snapshot.document.plate.materialSlots,
        sessionIds,
      );
      placements.push(placement);
    }

    const response = await convertGeneratePlate({
      plate_width_mm: snapshot.document.plate.widthMm,
      plate_depth_mm: snapshot.document.plate.heightMm,
      ...(plateZBoundariesUm.length > 0
        ? { plate_z_boundaries_um: [...plateZBoundariesUm] }
        : {}),
      objects: placements,
    });

    const downloadUrl = normalizeResourceUrl(response.download_url) ?? response.download_url;
    if (!downloadUrl) {
      throw new Error("Plate generation completed without a download URL");
    }

    const objectGenerations: Record<string, number> = {};
    for (let i = 0; i < resolvedObjects.length; i += 1) {
      const { object, generation } = resolvedObjects[i];
      objectGenerations[object.id] = generation;
      project.getState().finishTask(activeTasks[i], { modelUrl: downloadUrl });
    }

    const artifact: PlateExportArtifact = {
      downloadUrl,
      threemfDiskPath: response.threemf_disk_path ?? null,
      preview3dUrl:
        (response.preview_3d_url ? normalizeResourceUrl(response.preview_3d_url) : null) ??
        response.preview_3d_url ??
        null,
      warnings: response.warnings ?? [],
      projectId: snapshot.document.id,
      projectEpoch: snapshot.projectEpoch,
      plateSignature: serializePlateSignature(snapshot.document),
      objectGenerations,
    };

    return { status: "ok", response, artifact };
  } catch (error) {
    const materialSelection = materialSelectionFromExportError(error);
    if (materialSelection && placements.length > 0) {
      const combinedRecipeOverrides = placements.flatMap(
        (item) => item.params.recipe_overrides ?? [],
      );
      const coatingPlacement = placements.find((item) => Boolean(item.params.enable_coating));
      const preflightParams: ConvertGenerateRequest = {
        ...placements[0].params,
        enable_coating: Boolean(coatingPlacement),
        ...(coatingPlacement?.params.coating_material
          ? { coating_material: coatingPlacement.params.coating_material }
          : {}),
        ...(combinedRecipeOverrides.length > 0
          ? { recipe_overrides: combinedRecipeOverrides }
          : {}),
      };
      for (const task of activeTasks) {
        project.getState().failTask(task, tRuntime("native_material_dialog_title"));
      }
      return {
        status: "material_selection_required",
        selection: materialSelection,
        params: preflightParams,
      };
    }
    const message = apiErrorToVisibleMessage(error, tRuntime("project_operation_failed"));
    for (const task of activeTasks) {
      project.getState().failTask(task, message);
    }
    throw error;
  } finally {
    await Promise.allSettled(sessionIds.map((sessionId) => closeSession(sessionId)));
  }
}
