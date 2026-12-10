import { createStore } from "zustand/vanilla";
import { apiErrorToVisibleMessage } from "../api/client";
import { useConverterStore, DEFAULT_STATE } from "../stores/converter";
import type { ConverterState, GeneratedArtifactHandler } from "../stores/converter/types";
import { DEFAULT_SETTINGS, useSettingsStore, type SettingsState } from "../stores/settingsStore";
import { exportConverterRecipe } from "../recipe/exportRecipe";
import { isSvgImageFile } from "../utils/imageRotation";
import { resolveSourceFile } from "../utils/sourceFileOrigins";
import { tRuntime } from "../i18n/runtime";
import {
  ModelingMode,
  type BackingOutput,
  type ConvertGenerateRequest,
  type ExportMaterialSelection,
  type StructureMode,
} from "../api/types";
import type {
  InheritableObjectSettings,
  InheritableParamKey,
  ObjectDocument,
  ObjectTransform,
  PlateMaterialSlot,
  PlatePlan,
  PlateViewDisplaySettings,
  ProjectCommand,
  ProjectDocument,
  SourceAsset,
} from "./types";
import {
  buildClearObjectParameterOverrideCommand,
  buildSetGlobalObjectDefaultsCommand,
  buildSetObjectParameterOverrideCommand,
  buildSetPlateViewDisplayCommand,
  resolveEffectiveObjectParamsForObject,
  resolvePlateGlobalDefaults,
} from "./effectiveObjectParams";
import { arrangeCommand, transformCommand } from "./layout";
import { applyProjectCommand, createProject, validatePlate } from "./document";
import { createProjectStore, freezeTree } from "./store";
import { importProjectFiles, ProjectAssets, readImageDimensions } from "./importFiles";
import {
  joinConverterSettings,
  splitConverterSettings,
  syncPlatePresetSettings,
} from "./converterSettings";
import {
  applyConverterDevice,
  createConverterEditorPort,
  prepareConverterDevice,
  type PreparedConverterObject,
} from "./converterPort";
import {
  ProjectEditorBridge,
  type EditorPort,
  type PlateEditorSnapshot,
  type PlateExportRuntimeContext,
} from "./editorBridge";
import {
  executePlateExport,
  isPlateExportArtifactCurrent,
  serializePlateSignature,
  type PlateExportArtifact,
} from "./plateExport";
import {
  cancelActivePlatePreviewRun,
  restoreCachedPreviewToConverter,
  runWholePlatePreview,
  syncActiveObjectPreviewFromConverter,
  usePlatePreviewStore,
} from "./platePreview";
import { registerGeneratedArtifactInvalidator } from "../stores/generatedArtifactInvalidation";

const WINDOWS_RESERVED_FILENAME_RE = /^(con|prn|aux|nul|com[1-9]|lpt[1-9])$/i;
const MAX_PROJECT_FILENAME_BASE_LENGTH = 140;

export function sanitizeProjectFilenameBase(rawName: string): string {
  const withoutControlChars = Array.from(rawName, (ch) =>
    ch.charCodeAt(0) < 0x20 ? " " : ch,
  ).join("");
  let base = withoutControlChars
    .replace(/[\\/<>:"|?*]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  base = base.replace(/^\.+/, "").replace(/[. ]+$/, "").trim();
  base = base.replace(/\.(samina|lumina)\.json$/i, "").replace(/[. ]+$/, "").trim();
  if (base.length > MAX_PROJECT_FILENAME_BASE_LENGTH) {
    base = base.slice(0, MAX_PROJECT_FILENAME_BASE_LENGTH).replace(/[. ]+$/, "").trim();
  }
  if (!base || WINDOWS_RESERVED_FILENAME_RE.test(base)) {
    return "untitled";
  }
  return base;
}

function parseBedLabelDimensions(
  label: string,
): { widthMm: number; heightMm: number } | null {
  const match = label.match(/(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)\s*mm/i);
  if (!match) return null;
  const widthMm = Number(match[1]);
  const heightMm = Number(match[2]);
  if (!Number.isFinite(widthMm) || !Number.isFinite(heightMm) || widthMm <= 0 || heightMm <= 0) {
    return null;
  }
  return { widthMm, heightMm };
}

function resolvePlateBedDimensions(
  converterState: Pick<ConverterState, "bedSizes" | "bed_label">,
  settings: Pick<SettingsState, "printerModel" | "lastBedLabel">,
  preferPrinter: boolean,
): { widthMm: number; heightMm: number } | null {
  const byPrinter = settings.printerModel
    ? converterState.bedSizes.find((item) => item.printer_id === settings.printerModel)
    : undefined;
  const byLabel = converterState.bedSizes.find(
    (item) => item.label === converterState.bed_label,
  );
  const matched = preferPrinter ? (byPrinter ?? byLabel) : (byLabel ?? byPrinter);
  if (matched && matched.width_mm > 0 && matched.height_mm > 0) {
    return { widthMm: matched.width_mm, heightMm: matched.height_mm };
  }
  const parsedConverterLabel = parseBedLabelDimensions(converterState.bed_label);
  const parsedSettingsLabel = parseBedLabelDimensions(settings.lastBedLabel);
  if (
    preferPrinter &&
    parsedSettingsLabel &&
    settings.lastBedLabel !== DEFAULT_SETTINGS.lastBedLabel
  ) {
    return parsedSettingsLabel;
  }
  return parsedConverterLabel ?? parsedSettingsLabel;
}

function capturePlateRuntimeContext(): PlateExportRuntimeContext {
  const converter = useConverterStore.getState();
  const settings = useSettingsStore.getState();
  return {
    settings: {
      printerModel: settings.printerModel,
      slicerSoftware: settings.slicerSoftware,
      nozzleSize: settings.nozzleSize,
      deviceProfileId: settings.deviceProfileId,
      buildPlateId: settings.buildPlateId,
      custom3mfTemplateId: settings.custom3mfTemplateId,
      svgPixelsPerMm: settings.svgPixelsPerMm,
      materialDeltaE00Tolerance: settings.materialDeltaE00Tolerance,
      enableBaseLayerHeightModifier: settings.enableBaseLayerHeightModifier,
      enableWipeTowerAutoPlacement: settings.enableWipeTowerAutoPlacement,
      enableSolverCacheGridSelection: settings.enableSolverCacheGridSelection,
      solverCacheGridResolution: settings.solverCacheGridResolution,
      enableSmoothVectorPreview: settings.enableSmoothVectorPreview,
      theme: settings.theme,
    },
    catalog: {
      lutListFull: converter.lutListFull,
      legacyCatalogGroups: converter.legacyCatalogGroups,
      nativeBrandGroups: converter.nativeBrandGroups,
      bedSizes: converter.bedSizes,
    },
  };
}

function capturePlatePresetKey(
  converter: ConverterState,
  settings: SettingsState,
): string {
  return JSON.stringify({
    printerModel: settings.printerModel,
    slicerSoftware: settings.slicerSoftware,
    nozzleSize: settings.nozzleSize,
    deviceProfileId: settings.deviceProfileId,
    buildPlateId: settings.buildPlateId,
    custom3mfTemplateId: settings.custom3mfTemplateId,
    enableBaseLayerHeightModifier: settings.enableBaseLayerHeightModifier,
    enableWipeTowerAutoPlacement: settings.enableWipeTowerAutoPlacement,
    materialDeltaE00Tolerance: settings.materialDeltaE00Tolerance,
    enableSolverCacheGridSelection: settings.enableSolverCacheGridSelection,
    solverCacheGridResolution: settings.solverCacheGridResolution,
    source_version: converter.source_version,
    lut_name: converter.lut_name,
    lut_names: converter.lut_names,
    color_mode: converter.color_mode,
    selectedNativeBrandKey: converter.selectedNativeBrandKey,
    selectedNativeDbNames: converter.selectedNativeDbNames,
    color_layers: converter.color_layers,
    layer_height_mm: converter.layer_height_mm,
    selectedMaterialDirNames: converter.selectedMaterialDirNames,
    materialLayerCount: converter.materialLayerCount,
    materialLayerHeightMm: converter.materialLayerHeightMm,
    materialBackingMaterialDirName: converter.materialBackingMaterialDirName,
    materialDynamicLayerCountEnabled: converter.materialDynamicLayerCountEnabled,
    materialMinLayerCount: converter.materialMinLayerCount,
    materialMaxLayerCount: converter.materialMaxLayerCount,
    spacer_thick: converter.spacer_thick,
    base_spacer_thick: converter.base_spacer_thick,
    backing_infill_density_percent: converter.backing_infill_density_percent,
    structure_mode: converter.structure_mode,
    separate_backing: converter.separate_backing,
    backingOutput: converter.backingOutput,
    enable_coating: converter.enable_coating,
    coating_height_mm: converter.coating_height_mm,
    native_filament_profiles: converter.native_filament_profiles,
    nativeFilamentProfileScope: converter.nativeFilamentProfileScope,
  });
}

function captureMaterialSourceKey(converter: ConverterState): string {
  return JSON.stringify({
    source_version: converter.source_version,
    lut_name: converter.lut_name,
    lut_names: converter.lut_names,
    color_mode: converter.color_mode,
    selectedNativeBrandKey: converter.selectedNativeBrandKey,
    selectedNativeDbNames: converter.selectedNativeDbNames,
    color_layers: converter.color_layers,
    layer_height_mm: converter.layer_height_mm,
    selectedMaterialDirNames: converter.selectedMaterialDirNames,
    materialLayerCount: converter.materialLayerCount,
    materialLayerHeightMm: converter.materialLayerHeightMm,
    materialBackingMaterialDirName: converter.materialBackingMaterialDirName,
    materialDynamicLayerCountEnabled: converter.materialDynamicLayerCountEnabled,
    materialMinLayerCount: converter.materialMinLayerCount,
    materialMaxLayerCount: converter.materialMaxLayerCount,
  });
}

function captureLiveExportFingerprint(
  converter: ConverterState,
  settings: SettingsState,
): string {
  return JSON.stringify({
    presetKey: capturePlatePresetKey(converter, settings),
    svgPixelsPerMm: settings.svgPixelsPerMm,
    imageFile: converter.imageFile
      ? `${converter.imageFile.name}:${converter.imageFile.size}:${converter.imageFile.lastModified}`
      : null,
    sessionId: converter.sessionId,
    previewRequestRevision: converter.previewRequestRevision,
    editorContentRevision: converter.selectionDocument?.editor_content_revision ?? null,
    selectionRevision: converter.selectionDocument?.selection_revision ?? null,
  });
}

export function buildPlateMaterialSlots(
  existingSlots: readonly PlateMaterialSlot[],
  converter: Pick<ConverterState, "source_version" | "selectedMaterialDirNames">,
): PlateMaterialSlot[] {
  if (converter.source_version !== "material") {
    return [];
  }
  const dirs = converter.selectedMaterialDirNames ?? [];
  const existingByDir = new Map(
    existingSlots.map((slot) => [slot.directoryName ?? slot.profileId, slot]),
  );
  return dirs.map((dirName, index) => {
    const prev = existingByDir.get(dirName);
    return {
      id: prev?.id ?? `slot-${index + 1}`,
      directoryName: dirName,
      profileId: prev?.profileId ?? dirName,
      profileVersion: prev?.profileVersion ?? "unversioned",
    };
  });
}

function applyEffectiveInheritableToConverter(
  effective: InheritableObjectSettings,
): void {
  useConverterStore.setState({
    modeling_mode: effective.modeling_mode as ModelingMode,
    quantize_colors: effective.quantize_colors,
    quantize_colors_unlocked: effective.quantize_colors_unlocked,
    enable_cleanup: effective.enable_cleanup,
    hue_enable: effective.hue_enable,
    use_lut_constrained: effective.use_lut_constrained,
    auto_dynamic_range: effective.auto_dynamic_range,
    high_precision_3d_preview: effective.high_precision_3d_preview,
    chroma_gate: effective.chroma_gate,
    svg_hole_compensation_enabled: effective.svg_hole_compensation_enabled,
    svg_hole_max_area_mm2: effective.svg_hole_max_area_mm2,
    svg_hole_max_width_mm: effective.svg_hole_max_width_mm,
    enable_outline: effective.enable_outline,
    outline_width: effective.outline_width,
    downloadUrl: null,
    threemfDiskPath: null,
    generateWarnings: [],
  });
}

export function createProjectWorkspace() {
  const state = useConverterStore.getState();
  const initialSettings = useSettingsStore.getState();
  const parts = splitConverterSettings(exportConverterRecipe(state, initialSettings));
  const bed = resolvePlateBedDimensions(state, initialSettings, true);
  const assets = new ProjectAssets();
  const project = createProjectStore(
    createProject(crypto.randomUUID(), tRuntime("project_untitled"), {
      widthMm: bed?.widthMm ?? 256,
      heightMm: bed?.heightMm ?? 256,
      materialSlots: buildPlateMaterialSlots([], state),
      recipeLibraryVersion: null,
      zBoundariesUm: [],
      stackingDirection: "bottom-to-top",
      presets: { device: null, material: null, process: null },
      converterSettings: parts.plate,
    }),
    { getAssetSize: (id) => assets.sizeOf(id) },
  );
  const rawPort = createConverterEditorPort(() => ({
    projectId: project.getState().document.id,
    objectId: project.getState().selectedObjectId,
  }));
  let internalPortLoadDepth = 0;
  const port: EditorPort<PreparedConverterObject> = {
    async capture() {
      const captured = await rawPort.capture();
      const converter = useConverterStore.getState();
      const activeId = bridge.activeObjectId;
      if (
        activeId &&
        !converter.sessionId &&
        converter.pendingEditorProject &&
        (captured.recipe.color_ops.recipe_overrides?.length ?? 0) === 0
      ) {
        const activeObject = project
          .getState()
          .document.objects.find((item) => item.id === activeId);
        const persistedOverrides =
          activeObject?.converterSettings?.features.color_ops.recipe_overrides;
        if (
          activeObject?.editorCheckpointAssetId &&
          persistedOverrides &&
          persistedOverrides.length > 0
        ) {
          return {
            ...captured,
            recipe: {
              ...captured.recipe,
              color_ops: {
                ...captured.recipe.color_ops,
                recipe_overrides: structuredClone(persistedOverrides),
              },
            },
          };
        }
      }
      return captured;
    },
    prepare: rawPort.prepare,
    load(prepared) {
      internalPortLoadDepth += 1;
      try {
        rawPort.load(prepared);
      } finally {
        internalPortLoadDepth -= 1;
      }
    },
    capturePlateSettings: () =>
      splitConverterSettings(
        exportConverterRecipe(useConverterStore.getState(), useSettingsStore.getState()),
      ).plate,
    captureRuntimeContext: capturePlateRuntimeContext,
  };
  const bridge = new ProjectEditorBridge(project, assets, port);
  const ui = createStore<{
    busy: boolean;
    error: string | null;
    plateExport: PlateExportArtifact | null;
    plateExportStale: boolean;
  }>(() => ({
    busy: false,
    error: null,
    plateExport: null,
    plateExportStale: false,
  }));

  let artifactExternallyInvalidated = false;
  let localInvalidationRevision = 0;
  const platePresetBatchDepth = 0;
  let pendingPlateSync: { bed: boolean; preferPrinter: boolean; presets: boolean } | null = null;
  let lastPlatePresetKey = capturePlatePresetKey(state, initialSettings);

  function markPlateExportStaleFromPresetChange(): void {
    localInvalidationRevision += 1;
    const currentExport = ui.getState().plateExport;
    if (!currentExport) return;
    artifactExternallyInvalidated = true;
    if (!ui.getState().plateExportStale) {
      ui.setState({ plateExportStale: true });
    }
    if (useConverterStore.getState().downloadUrl === currentExport.downloadUrl) {
      useConverterStore.setState({
        downloadUrl: null,
        threemfDiskPath: null,
        generateWarnings: [],
      });
    }
  }

  function applyPlateSync(request: { bed: boolean; preferPrinter: boolean; presets: boolean }): void {
    if (internalPortLoadDepth > 0) return;
    if (ui.getState().busy || bridge.isBusy || platePresetBatchDepth > 0) {
      pendingPlateSync = pendingPlateSync
        ? {
            bed: pendingPlateSync.bed || request.bed,
            preferPrinter: request.bed ? request.preferPrinter : pendingPlateSync.preferPrinter,
            presets: pendingPlateSync.presets || request.presets,
          }
        : { ...request };
      return;
    }
    const projectState = project.getState();
    const currentPlate = projectState.document.plate;
    let nextWidthMm = currentPlate.widthMm;
    let nextHeightMm = currentPlate.heightMm;
    if (request.bed) {
      const nextBed = resolvePlateBedDimensions(
        useConverterStore.getState(),
        useSettingsStore.getState(),
        request.preferPrinter,
      );
      if (nextBed) {
        nextWidthMm = nextBed.widthMm;
        nextHeightMm = nextBed.heightMm;
      }
    }
    let nextConverterSettings = currentPlate.converterSettings;
    let nextMaterialSlots = currentPlate.materialSlots;
    if (request.presets) {
      const converterSnapshot = useConverterStore.getState();
      const syncedSettings = syncPlatePresetSettings(
        currentPlate.converterSettings,
        useSettingsStore.getState(),
        converterSnapshot,
      );
      if (syncedSettings) {
        nextConverterSettings = syncedSettings;
      }
      nextMaterialSlots = buildPlateMaterialSlots(
        currentPlate.materialSlots,
        converterSnapshot,
      );
    }
    const nextPlate = {
      ...currentPlate,
      widthMm: nextWidthMm,
      heightMm: nextHeightMm,
      materialSlots: nextMaterialSlots,
      converterSettings: nextConverterSettings,
    };
    if (JSON.stringify(nextPlate) === JSON.stringify(currentPlate)) {
      return;
    }
    const isEmptyUntouched =
      projectState.document.objects.length === 0 &&
      projectState.past.length === 0 &&
      projectState.future.length === 0 &&
      projectState.savedDocument === null;
    if (isEmptyUntouched) {
      validatePlate(nextPlate);
      const nextDocument = freezeTree(
        structuredClone({ ...projectState.document, plate: nextPlate }),
      );
      project.setState({ document: nextDocument });
      return;
    }
    project.getState().execute({
      type: "set-plate",
      plate: nextPlate,
    });
  }

  function flushPendingPlateSync(): void {
    if (
      !pendingPlateSync ||
      internalPortLoadDepth > 0 ||
      ui.getState().busy ||
      bridge.isBusy ||
      platePresetBatchDepth > 0
    ) {
      return;
    }
    const request = pendingPlateSync;
    pendingPlateSync = null;
    applyPlateSync(request);
  }

  function syncPlatePresetsToDocument(): void {
    applyPlateSync({ bed: false, preferPrinter: false, presets: true });
  }

  const unsubscribeArtifactInvalidator = registerGeneratedArtifactInvalidator(() => {
    if (internalPortLoadDepth > 0) return;
    markPlateExportStaleFromPresetChange();
  });

  const unsubscribeSettings = useSettingsStore.subscribe((next, previous) => {
    const nextKey = capturePlatePresetKey(useConverterStore.getState(), next);
    if (internalPortLoadDepth > 0) {
      lastPlatePresetKey = nextKey;
      return;
    }
    const bedChanged =
      next.printerModel !== previous.printerModel ||
      next.lastBedLabel !== previous.lastBedLabel;
    const presetChanged = nextKey !== lastPlatePresetKey;
    if (presetChanged) {
      lastPlatePresetKey = nextKey;
      markPlateExportStaleFromPresetChange();
    }
    if (bedChanged || presetChanged) {
      applyPlateSync({
        bed: bedChanged,
        preferPrinter: true,
        presets: presetChanged,
      });
    }
  });

  const unsubscribeConverter = useConverterStore.subscribe((next, previous) => {
    const nextKey = capturePlatePresetKey(next, useSettingsStore.getState());
    if (internalPortLoadDepth > 0) {
      lastPlatePresetKey = nextKey;
      return;
    }
    const bedLabelChanged = next.bed_label !== previous.bed_label;
    const bedSizesChanged = next.bedSizes !== previous.bedSizes;
    const bedChanged = bedLabelChanged || bedSizesChanged;
    const presetChanged = nextKey !== lastPlatePresetKey;
    const nativeProfilesChanged =
      next.native_filament_profiles !== previous.native_filament_profiles ||
      next.nativeFilamentProfileScope !== previous.nativeFilamentProfileScope;
    const materialBindingsChanged =
      next.source_version !== previous.source_version ||
      next.selectedMaterialDirNames !== previous.selectedMaterialDirNames;
    if (presetChanged) {
      lastPlatePresetKey = nextKey;
      markPlateExportStaleFromPresetChange();
    }
    if (bedChanged || (presetChanged && (nativeProfilesChanged || materialBindingsChanged))) {
      applyPlateSync({
        bed: bedChanged,
        preferPrinter: !bedLabelChanged,
        presets: presetChanged && (nativeProfilesChanged || materialBindingsChanged),
      });
    }
    const previewFinishedLoading = previous.isLoading && !next.isLoading;
    const previewArtifactChanged =
      previewFinishedLoading ||
      next.sessionId !== previous.sessionId ||
      next.previewImageUrl !== previous.previewImageUrl ||
      next.previewBaseImageUrl !== previous.previewBaseImageUrl ||
      next.previewGlbUrl !== previous.previewGlbUrl ||
      next.palette !== previous.palette ||
      next.colorContours !== previous.colorContours;
    if (
      previewArtifactChanged &&
      bridge.activeObjectId !== null &&
      next.sessionId &&
      (next.previewImageUrl || next.previewBaseImageUrl) &&
      !next.isLoading
    ) {
      const proj = project.getState();
      syncActiveObjectPreviewFromConverter(
        proj.document,
        proj.projectEpoch,
        bridge.activeObjectId,
        next,
      );
    }
  });

  const unsubscribeProject = project.subscribe((next, previous) => {
    const currentExport = ui.getState().plateExport;
    if (currentExport) {
      const isCurrent =
        !artifactExternallyInvalidated && isPlateExportArtifactCurrent(currentExport, project);
      const nextStale = !isCurrent;
      if (ui.getState().plateExportStale !== nextStale) {
        ui.setState({ plateExportStale: nextStale });
        if (nextStale && useConverterStore.getState().downloadUrl === currentExport.downloadUrl) {
          useConverterStore.setState({
            downloadUrl: null,
            threemfDiskPath: null,
            generateWarnings: [],
          });
        }
      }
    }
    if (next.document !== previous.document || next.projectEpoch !== previous.projectEpoch) {
      usePlatePreviewStore.getState().pruneToObjects(
        next.document.id,
        next.projectEpoch,
        new Set(next.document.objects.map((o) => o.id)),
      );
      const plateChanged =
        next.document.id !== previous.document.id ||
        next.projectEpoch !== previous.projectEpoch ||
        serializePlateSignature(next.document) !== serializePlateSignature(previous.document);
      const ownsDownloads =
        next.document.objects.length > 0 ||
        previous.document.objects.length > 0 ||
        Boolean(currentExport);
      if (plateChanged && ownsDownloads) {
        const converterState = useConverterStore.getState();
        const matchesCurrentArtifact = Boolean(
          currentExport &&
            !ui.getState().plateExportStale &&
            converterState.downloadUrl === currentExport.downloadUrl,
        );
        if (
          !matchesCurrentArtifact &&
          (converterState.downloadUrl || converterState.threemfDiskPath)
        ) {
          useConverterStore.setState({
            downloadUrl: null,
            threemfDiskPath: null,
            generateWarnings: [],
          });
        }
      }
    }
  });

  async function perform(action: () => Promise<void | false>) {
    if (ui.getState().busy) {
      ui.setState({ error: tRuntime("project_wait_operation") });
      return false;
    }
    ui.setState({ busy: true, error: null });
    try {
      if ((await action()) === false) return false;
      return true;
    } catch (error) {
      ui.setState({
        error: apiErrorToVisibleMessage(error, tRuntime("project_operation_failed")),
      });
      return false;
    } finally {
      ui.setState({ busy: false });
      flushPendingPlateSync();
    }
  }

  function configureObject(
    object: ObjectDocument,
    recipe = exportConverterRecipe(DEFAULT_STATE, useSettingsStore.getState()),
  ) {
    const local = splitConverterSettings(recipe).object;
    return { ...object, converterSettings: { ...local, heightmapAssetId: null, workshopSource: null } };
  }

  async function adoptCurrentEditor() {
    if (bridge.activeObjectId !== null) return;
    const current = useConverterStore.getState();
    if (!current.imageFile) return;
    const capture = await port.capture();
    const original = resolveSourceFile(capture.workingFile) ?? capture.workingFile;
    const ids = await importProjectFiles(project, assets, [original], {
      widthMm: capture.recipe.base.target_width_mm,
      configureObject: (object) => configureObject(object, capture.recipe),
    });
    bridge.bindCurrentObject(ids[0]);
    await bridge.flush();
  }

  async function loadDocument(
    document: ProjectDocument,
    nextAssets: ProjectAssets,
    commit: () => void,
    preferredObjectId?: string,
  ) {
    const owner = project.getState();
    const target =
      (preferredObjectId
        ? document.objects.find((object) => object.id === preferredObjectId)
        : undefined) ??
      document.objects.find((object) => object.id === owner.selectedObjectId) ??
      document.objects[0];
    const captured = useConverterStore.getState().imageFile ? await port.capture() : null;
    const editorBefore = useConverterStore.getState();
    const settingsBefore = useSettingsStore.getState();
    const shared = document.plate.converterSettings;
    const defaults = exportConverterRecipe(DEFAULT_STATE, settingsBefore);
    const emptyRecipe =
      !target && shared
        ? {
            ...defaults,
            base: { ...defaults.base, ...shared.base },
            geometry: { ...defaults.geometry, ...shared.geometry },
            source: shared.source
              ? {
                  model_enable: false,
                  model_only: false,
                  model_threshold: null,
                  model_margin: null,
                  ...defaults.source,
                  ...shared.source,
                }
              : undefined,
            device: shared.device,
          }
        : null;
    const empty = emptyRecipe
      ? {
          recipe: emptyRecipe,
          machineProfileId: await prepareConverterDevice(emptyRecipe),
        }
      : null;
    const prepared = target
      ? await port.prepare({
          recipe: joinConverterSettings(target, document.plate),
          originalFile: nextAssets.get(
            document.sources.find((source) => source.id === target.sourceId)!.sha256,
          ),
          workingFile: nextAssets.get(target.workingImage.assetId),
          heightmapFile: target.converterSettings?.heightmapAssetId
            ? nextAssets.get(target.converterSettings.heightmapAssetId)
            : null,
          editorFile: target.editorCheckpointAssetId
            ? nextAssets.get(target.editorCheckpointAssetId)
            : null,
          workshopSource: target.converterSettings?.workshopSource ?? null,
        })
      : null;
    const rollback = captured
      ? await port.prepare({ ...captured, originalFile: captured.originalFile ?? captured.workingFile })
      : null;
    if (
      project.getState().document !== owner.document ||
      project.getState().projectEpoch !== owner.projectEpoch ||
      (captured && !captured.isCurrent()) ||
      (!captured &&
        (useConverterStore.getState() !== editorBefore ||
          useSettingsStore.getState() !== settingsBefore))
    ) {
      throw new Error("Editor changed while restoring the project");
    }
    internalPortLoadDepth += 1;
    try {
      if (prepared) {
        port.load(prepared);
      } else {
        if (empty) applyConverterDevice(empty.recipe, empty.machineProfileId);
        useConverterStore.getState().setImageFile(null);
      }
    } catch (error) {
      if (rollback) port.load(rollback);
      else {
        useSettingsStore.setState(settingsBefore);
        useConverterStore.setState(editorBefore);
      }
      throw error;
    } finally {
      pendingPlateSync = null;
      lastPlatePresetKey = capturePlatePresetKey(
        useConverterStore.getState(),
        useSettingsStore.getState(),
      );
      internalPortLoadDepth -= 1;
    }
    commit();
    bridge.clearBinding();
    if (target) bridge.bindCurrentObject(target.id);
  }

  function moveHistory(direction: "undo" | "redo") {
    return perform(async () => {
      if (direction === "undo") {
        const preFlushDoc = project.getState().document;
        const preFlushPast = project.getState().past;
        const preFlushFuture = project.getState().future;
        await bridge.flush();
        if (
          project.getState().past.length > preFlushPast.length &&
          JSON.stringify(project.getState().document) === JSON.stringify(preFlushDoc)
        ) {
          project.setState({
            document: preFlushDoc,
            past: preFlushPast,
            future: preFlushFuture,
          });
        }
      }
      const current = project.getState();
      const target = (direction === "undo" ? current.past : current.future).at(-1);
      if (target) await loadDocument(target, assets, () => project.getState()[direction]());
    });
  }

  const workspace = {
    project,
    assets,
    bridge,
    ui,
    importFiles(files: File[]) {
      return perform(async () => {
        await adoptCurrentEditor();
        await bridge.flush();
        const current = useConverterStore.getState();
        if (bridge.activeObjectId === null) {
          project.getState().execute({
            type: "set-plate",
            plate: {
              ...project.getState().document.plate,
              materialSlots: buildPlateMaterialSlots(
                project.getState().document.plate.materialSlots,
                current,
              ),
              converterSettings: splitConverterSettings(
                exportConverterRecipe(current, useSettingsStore.getState()),
              ).plate,
            },
          });
        }
        const ids = await importProjectFiles(project, assets, files, {
          widthMm: current.target_width_mm,
          configureObject: (object) => {
            const configured = configureObject(object);
            const file = assets.get(object.workingImage.assetId);
            if (file.type === "image/svg+xml" || /\.svg$/i.test(file.name)) {
              configured.converterSettings.base.modeling_mode = ModelingMode.VECTOR;
              const plateGlobalMode =
                project.getState().document.plate.globalObjectDefaults?.modeling_mode;
              if (plateGlobalMode !== undefined && plateGlobalMode !== ModelingMode.VECTOR) {
                configured.parameterOverrides = {
                  ...configured.parameterOverrides,
                  modeling_mode: ModelingMode.VECTOR,
                };
              }
            }
            return configured;
          },
        });
        if (ids.length > 0) await bridge.activate(ids[0]);
      });
    },
    activate(objectId: string) {
      return perform(async () => {
        const prevActiveId = bridge.activeObjectId;
        if (prevActiveId && prevActiveId !== objectId) {
          const prevProj = project.getState();
          syncActiveObjectPreviewFromConverter(
            prevProj.document,
            prevProj.projectEpoch,
            prevActiveId,
          );
        }
        await bridge.activate(objectId);
        internalPortLoadDepth += 1;
        try {
          const nextProj = project.getState();
          restoreCachedPreviewToConverter(
            nextProj.document,
            nextProj.projectEpoch,
            objectId,
          );
        } finally {
          lastPlatePresetKey = capturePlatePresetKey(
            useConverterStore.getState(),
            useSettingsStore.getState(),
          );
          internalPortLoadDepth -= 1;
        }
      });
    },
    previewPlate(options?: { forceActive?: boolean; forcePeers?: boolean; switchTo3D?: boolean }) {
      return runWholePlatePreview({
        getDocument: () => project.getState().document,
        getProjectEpoch: () => project.getState().projectEpoch,
        getActiveObjectId: () => bridge.activeObjectId ?? project.getState().selectedObjectId,
        assets,
        flushActive: async () => {
          if (ui.getState().busy || bridge.isBusy) return;
          await adoptCurrentEditor();
          await bridge.flush();
        },
        forceActive: options?.forceActive ?? true,
        forcePeers: options?.forcePeers ?? false,
        switchTo3D: options?.switchTo3D ?? true,
      });
    },
    cancelPlatePreview() {
      cancelActivePlatePreviewRun();
    },
    deselect() {
      return perform(async () => {
        await bridge.flush();
        const prevContext = useConverterStore.getState().conversionParameterContext;
        internalPortLoadDepth += 1;
        try {
          if (prevContext === "project") {
            useConverterStore.setState({ conversionParameterContext: "restoring" });
          }
          useConverterStore.getState().setImageFile(null);
          if (prevContext === "project") {
            useConverterStore.setState({ conversionParameterContext: "project" });
          }
        } finally {
          lastPlatePresetKey = capturePlatePresetKey(
            useConverterStore.getState(),
            useSettingsStore.getState(),
          );
          internalPortLoadDepth -= 1;
        }
        bridge.clearBinding();
      });
    },
    transformObject(objectId: string, patch: Partial<ObjectTransform>, expected?: ObjectTransform) {
      return perform(async () => {
        await bridge.flush();
        const current = project.getState().document;
        const object = current.objects.find((item) => item.id === objectId);
        if (!object) throw new Error("Object no longer exists");
        if (expected && JSON.stringify(object.transform) !== JSON.stringify(expected)) {
          throw new Error("Object changed while editing its layout");
        }
        const command = transformCommand(object, patch);
        const target = applyProjectCommand(current, command);
        const next = target.objects.find((item) => item.id === objectId)!;
        if (
          bridge.activeObjectId === objectId &&
          (next.transform.widthMm !== object.transform.widthMm ||
            next.transform.heightMm !== object.transform.heightMm)
        ) {
          await loadDocument(target, assets, () => project.getState().execute(command));
        } else {
          project.getState().execute(command);
        }
      });
    },
    async adoptCurrentEditor(): Promise<string | null> {
      let adoptedId: string | null = bridge.activeObjectId;
      const success = await perform(async () => {
        await adoptCurrentEditor();
        adoptedId = bridge.activeObjectId;
      });
      return success ? adoptedId : null;
    },
    async replaceObjectFile(objectId: string, file: File): Promise<boolean> {
      return perform(async () => {
        if (useConverterStore.getState().contentCommitStatus === "unknown") {
          throw new Error(tRuntime("recipe_export_wait_edits"));
        }
        await bridge.flush();
        const initialState = project.getState();
        const initialDoc = initialState.document;
        const initialObject = initialDoc.objects.find((item) => item.id === objectId);
        if (!initialObject) throw new Error("Object no longer exists");

        const isSvg = isSvgImageFile(file);
        const dims = await readImageDimensions(file);
        const nextAssetId = await assets.add(file);

        const latestState = project.getState();
        if (latestState.projectEpoch !== initialState.projectEpoch) {
          throw new Error("Project changed while replacing object");
        }
        const latestDoc = latestState.document;
        const latestObject = latestDoc.objects.find((item) => item.id === objectId);
        if (!latestObject) throw new Error("Object no longer exists");

        const nextWidthMm = latestObject.transform.widthMm;
        const nextHeightMm =
          latestObject.transform.lockAspectRatio && dims.width > 0 && dims.height > 0
            ? Number(((nextWidthMm * dims.height) / dims.width).toFixed(3))
            : latestObject.transform.heightMm;

        const nextSourceId = crypto.randomUUID();
        const nextSource: SourceAsset = {
          id: nextSourceId,
          kind: isSvg ? "svg" : "raster",
          filename: file.name,
          mimeType: file.type || (isSvg ? "image/svg+xml" : "image/png"),
          byteLength: file.size,
          sha256: nextAssetId,
          width: dims.width,
          height: dims.height,
          ...(dims.viewport ? { viewport: dims.viewport } : {}),
        };

        const nextConverterSettings = latestObject.converterSettings
          ? structuredClone(latestObject.converterSettings)
          : undefined;
        if (nextConverterSettings) {
          if (isSvg) {
            nextConverterSettings.base.modeling_mode = ModelingMode.VECTOR;
          } else if (nextConverterSettings.base.modeling_mode === ModelingMode.VECTOR) {
            nextConverterSettings.base.modeling_mode = ModelingMode.HIGH_FIDELITY;
          }
          nextConverterSettings.features.color_ops.recipe_overrides = [];
          nextConverterSettings.features.color_ops.replacement_regions = [];
          nextConverterSettings.features.color_ops.free_color_set = [];
        }

        const nextOverrides = latestObject.parameterOverrides
          ? { ...latestObject.parameterOverrides }
          : undefined;
        const replaceGlobalMode = latestDoc.plate.globalObjectDefaults?.modeling_mode;
        let resolvedReplaceOverrides = nextOverrides;
        if (isSvg) {
          if (replaceGlobalMode !== undefined && replaceGlobalMode !== ModelingMode.VECTOR) {
            resolvedReplaceOverrides = {
              ...(nextOverrides ?? {}),
              modeling_mode: ModelingMode.VECTOR,
            };
          }
        } else if (resolvedReplaceOverrides?.modeling_mode === ModelingMode.VECTOR) {
          if (replaceGlobalMode === undefined || replaceGlobalMode === ModelingMode.VECTOR) {
            resolvedReplaceOverrides = {
              ...resolvedReplaceOverrides,
              modeling_mode: ModelingMode.HIGH_FIDELITY,
            };
          } else {
            delete resolvedReplaceOverrides.modeling_mode;
          }
        }

        const nextRevision = latestObject.workingImage.revision + 1;
        const replaceCommand: ProjectCommand = {
          type: "replace-object-source",
          objectId,
          source: nextSource,
          changes: {
            name: file.name,
            placement: latestObject.placement,
            transform: {
              ...latestObject.transform,
              widthMm: nextWidthMm,
              heightMm: nextHeightMm,
            },
            outline: latestObject.outline,
            workingImage: { assetId: nextAssetId, revision: nextRevision },
            editorCheckpointAssetId: null,
            colorEdits: [],
            ...(resolvedReplaceOverrides ? { parameterOverrides: resolvedReplaceOverrides } : {}),
            ...(nextConverterSettings ? { converterSettings: nextConverterSettings } : {}),
          },
        };

        const target = applyProjectCommand(latestDoc, replaceCommand);
        await loadDocument(
          target,
          assets,
          () => {
            project.getState().execute(replaceCommand);
          },
          objectId,
        );
      });
    },
    arrange({ gapMm }: { gapMm: number }) {
      return perform(async () => {
        await bridge.flush();
        project.getState().execute(arrangeCommand(project.getState().document, gapMm));
      });
    },
    undo() {
      return moveHistory("undo");
    },
    redo() {
      return moveHistory("redo");
    },
    remove(objectId: string) {
      return perform(async () => {
        await bridge.flush();
        const command = { type: "delete" as const, objectId };
        const target = applyProjectCommand(project.getState().document, command);
        await loadDocument(target, assets, () => project.getState().execute(command));
      });
    },
    duplicate(objectId: string) {
      return perform(async () => {
        await bridge.flush();
        const newId = crypto.randomUUID();
        project.getState().execute({ type: "duplicate", objectId, newId });
        await bridge.activate(newId);
      });
    },
    togglePlacement(objectId: string) {
      return perform(async () => {
        await bridge.flush();
        const object = project.getState().document.objects.find((item) => item.id === objectId);
        if (!object) return;
        project.getState().execute({
          type: "edit-object",
          objectId,
          changes: {
            placement: object.placement === "plate" ? "pending" : "plate",
          },
        });
      });
    },
    async capturePlateInputs(): Promise<PlateEditorSnapshot | null> {
      let snapshot: PlateEditorSnapshot | null = null;
      const success = await perform(async () => {
        await adoptCurrentEditor();
        snapshot = await bridge.capturePlate();
      });
      return success ? snapshot : null;
    },
    async exportPlate(onGenerated?: GeneratedArtifactHandler): Promise<PlateExportArtifact | null> {
      let result: PlateExportArtifact | null = null;
      let pendingSelection: {
        selection: ExportMaterialSelection;
        params: ConvertGenerateRequest;
        projectId: string;
        projectEpoch: number;
        plateSignature: string;
        materialSourceKey: string;
      } | null = null;
      const success = await perform(async () => {
        useConverterStore.setState({
          error: null,
          downloadUrl: null,
          threemfDiskPath: null,
          generateWarnings: [],
        });
        await adoptCurrentEditor();
        const snapshot = await bridge.capturePlate();
        const invalidationRevisionAtCapture = localInvalidationRevision;
        const converterAtCapture = useConverterStore.getState();
        const settingsAtCapture = useSettingsStore.getState();
        const presetKeyAtCapture = capturePlatePresetKey(converterAtCapture, settingsAtCapture);
        const liveFingerprintAtCapture = captureLiveExportFingerprint(
          converterAtCapture,
          settingsAtCapture,
        );
        const snapshotSignature = serializePlateSignature(snapshot.document);
        const materialSourceKeyAtCapture = captureMaterialSourceKey(converterAtCapture);

        const isCaptureStillCurrent = (artifact?: PlateExportArtifact): boolean => {
          const currentConverter = useConverterStore.getState();
          const currentSettings = useSettingsStore.getState();
          const currentPresetKey = capturePlatePresetKey(currentConverter, currentSettings);
          const currentLiveFingerprint = captureLiveExportFingerprint(
            currentConverter,
            currentSettings,
          );
          const docMatches = artifact
            ? isPlateExportArtifactCurrent(artifact, project)
            : project.getState().document.id === snapshot.document.id &&
              project.getState().projectEpoch === snapshot.projectEpoch &&
              serializePlateSignature(project.getState().document) === snapshotSignature;
          return (
            invalidationRevisionAtCapture === localInvalidationRevision &&
            currentPresetKey === presetKeyAtCapture &&
            currentLiveFingerprint === liveFingerprintAtCapture &&
            docMatches
          );
        };

        const execution = await executePlateExport(snapshot, project);
        if (execution.status === "material_selection_required") {
          if (isCaptureStillCurrent()) {
            pendingSelection = {
              selection: execution.selection,
              params: execution.params,
              projectId: snapshot.document.id,
              projectEpoch: snapshot.projectEpoch,
              plateSignature: snapshotSignature,
              materialSourceKey: materialSourceKeyAtCapture,
            };
          }
          return false;
        }
        const { artifact } = execution;
        const stillCurrent = isCaptureStillCurrent(artifact);
        lastPlatePresetKey = capturePlatePresetKey(
          useConverterStore.getState(),
          useSettingsStore.getState(),
        );
        artifactExternallyInvalidated = !stillCurrent;
        ui.setState({ plateExport: artifact, plateExportStale: !stillCurrent });
        if (!stillCurrent) {
          result = null;
          return;
        }
        result = artifact;
        useConverterStore.setState({
          downloadUrl: artifact.downloadUrl,
          downloadFormat: "3mf",
          threemfDiskPath: artifact.threemfDiskPath,
          generateWarnings: artifact.warnings,
        });
      });
      if (pendingSelection) {
        const currentSelection = pendingSelection as {
          selection: ExportMaterialSelection;
          params: ConvertGenerateRequest;
          projectId: string;
          projectEpoch: number;
          plateSignature: string;
          materialSourceKey: string;
        };
        const storeApi = useConverterStore.getState() as ConverterState & {
          presentPlateNativeMaterialSelection?: (
            selection: ExportMaterialSelection,
            params: ConvertGenerateRequest,
            onConfirm: () => Promise<void>,
            isStillCurrent: () => boolean,
          ) => void;
        };
        if (typeof storeApi.presentPlateNativeMaterialSelection === "function") {
          storeApi.presentPlateNativeMaterialSelection(
            currentSelection.selection,
            currentSelection.params,
            async () => {
              syncPlatePresetsToDocument();
              const retryArtifact = await workspace.exportPlate(onGenerated);
              if (!retryArtifact) {
                const retryError = ui.getState().error;
                if (retryError) {
                  useConverterStore.setState({ error: retryError });
                }
              }
            },
            () => {
              const currentState = project.getState();
              return (
                currentState.document.id === currentSelection.projectId &&
                currentState.projectEpoch === currentSelection.projectEpoch &&
                serializePlateSignature(currentState.document) === currentSelection.plateSignature &&
                captureMaterialSourceKey(useConverterStore.getState()) ===
                  currentSelection.materialSourceKey
              );
            },
          );
        }
        return null;
      }
      const artifact = success ? (result as PlateExportArtifact | null) : null;
      if (artifact && !ui.getState().plateExportStale &&
          useConverterStore.getState().downloadUrl === artifact.downloadUrl) {
        onGenerated?.(artifact.downloadUrl, "3mf");
      }
      return artifact;
    },
    disposeRuntime() {
      cancelActivePlatePreviewRun();
      unsubscribeArtifactInvalidator();
      unsubscribeSettings();
      unsubscribeConverter();
      unsubscribeProject();
    },
    updateGlobalObjectDefaults(patch: Partial<InheritableObjectSettings>): Promise<boolean> {
      return perform(async () => {
        if (bridge.activeObjectId !== null) {
          await bridge.flush();
        }
        const currentDoc = project.getState().document;
        const command = buildSetGlobalObjectDefaultsCommand(currentDoc, patch);
        project.getState().execute(command);
        const updatedDoc = project.getState().document;
        if (updatedDoc === currentDoc) return false;

        localInvalidationRevision += 1;
        if (ui.getState().plateExport) {
          artifactExternallyInvalidated = true;
          ui.setState({ plateExportStale: true });
        }

        const activeId = bridge.activeObjectId ?? project.getState().selectedObjectId;
        const activeObj = activeId
          ? (updatedDoc.objects.find((item) => item.id === activeId) ?? null)
          : null;
        const effective = activeObj
          ? resolveEffectiveObjectParamsForObject(activeObj, updatedDoc.plate).values
          : resolvePlateGlobalDefaults(updatedDoc.plate);
        internalPortLoadDepth += 1;
        try {
          applyEffectiveInheritableToConverter(effective);
          lastPlatePresetKey = capturePlatePresetKey(
            useConverterStore.getState(),
            useSettingsStore.getState(),
          );
        } finally {
          internalPortLoadDepth -= 1;
        }
      });
    },
    setObjectParameterOverride(
      objectId: string,
      patch: Partial<InheritableObjectSettings>,
    ): Promise<boolean> {
      return perform(async () => {
        if (bridge.activeObjectId === objectId) {
          await bridge.flush();
        }
        const currentDoc = project.getState().document;
        const command = buildSetObjectParameterOverrideCommand(currentDoc, objectId, patch);
        project.getState().execute(command);
        const updatedDoc = project.getState().document;
        if (updatedDoc === currentDoc) return false;

        localInvalidationRevision += 1;
        if (ui.getState().plateExport) {
          artifactExternallyInvalidated = true;
          ui.setState({ plateExportStale: true });
        }

        if ((bridge.activeObjectId ?? project.getState().selectedObjectId) === objectId) {
          const activeObj = updatedDoc.objects.find((item) => item.id === objectId);
          if (activeObj) {
            const effective = resolveEffectiveObjectParamsForObject(activeObj, updatedDoc.plate).values;
            internalPortLoadDepth += 1;
            try {
              applyEffectiveInheritableToConverter(effective);
              lastPlatePresetKey = capturePlatePresetKey(
                useConverterStore.getState(),
                useSettingsStore.getState(),
              );
            } finally {
              internalPortLoadDepth -= 1;
            }
          }
        }
      });
    },
    clearObjectParameterOverrides(
      objectId: string,
      keys?: readonly InheritableParamKey[],
    ): Promise<boolean> {
      return perform(async () => {
        if (bridge.activeObjectId === objectId) {
          await bridge.flush();
        }
        const currentDoc = project.getState().document;
        const command = buildClearObjectParameterOverrideCommand(currentDoc, objectId, keys);
        project.getState().execute(command);
        const updatedDoc = project.getState().document;
        if (updatedDoc === currentDoc) return false;

        localInvalidationRevision += 1;
        if (ui.getState().plateExport) {
          artifactExternallyInvalidated = true;
          ui.setState({ plateExportStale: true });
        }

        if ((bridge.activeObjectId ?? project.getState().selectedObjectId) === objectId) {
          const activeObj = updatedDoc.objects.find((item) => item.id === objectId);
          if (activeObj) {
            const effective = resolveEffectiveObjectParamsForObject(activeObj, updatedDoc.plate).values;
            internalPortLoadDepth += 1;
            try {
              applyEffectiveInheritableToConverter(effective);
              lastPlatePresetKey = capturePlatePresetKey(
                useConverterStore.getState(),
                useSettingsStore.getState(),
              );
            } finally {
              internalPortLoadDepth -= 1;
            }
          }
        }
      });
    },
    updateGlobalPlateGeometry(patch: {
      structure_mode?: StructureMode;
      spacer_thick?: number;
      backing_infill_density_percent?: number;
      separate_backing?: boolean;
      backing_output?: BackingOutput;
    }): Promise<boolean> {
      return perform(async () => {
        if (bridge.activeObjectId !== null) {
          await bridge.flush();
        }
        const currentDoc = project.getState().document;
        const live = useConverterStore.getState();
        const settingsState = useSettingsStore.getState();
        const synced =
          syncPlatePresetSettings(currentDoc.plate.converterSettings, settingsState, live) ??
          splitConverterSettings(exportConverterRecipe(live, settingsState)).plate;
        const nextGeometry = {
          ...synced.geometry,
          ...(patch.structure_mode !== undefined ? { structure_mode: patch.structure_mode } : {}),
          ...(patch.spacer_thick !== undefined ? { spacer_thick: patch.spacer_thick } : {}),
          ...(patch.backing_infill_density_percent !== undefined
            ? { backing_infill_density_percent: Math.round(patch.backing_infill_density_percent) }
            : {}),
          ...(patch.separate_backing !== undefined ? { separate_backing: patch.separate_backing } : {}),
          ...(patch.backing_output !== undefined ? { backing_output: patch.backing_output } : {}),
        };
        const nextPlate: PlatePlan = {
          ...currentDoc.plate,
          converterSettings: {
            ...synced,
            geometry: nextGeometry,
          },
        };
        project.getState().execute({ type: "set-plate", plate: nextPlate });

        localInvalidationRevision += 1;
        if (ui.getState().plateExport) {
          artifactExternallyInvalidated = true;
          ui.setState({ plateExportStale: true });
        }

        internalPortLoadDepth += 1;
        try {
          useConverterStore.setState({
            ...(patch.structure_mode !== undefined ? { structure_mode: patch.structure_mode } : {}),
            ...(patch.spacer_thick !== undefined ? { spacer_thick: patch.spacer_thick } : {}),
            ...(patch.backing_infill_density_percent !== undefined
              ? { backing_infill_density_percent: Math.round(patch.backing_infill_density_percent) }
              : {}),
            ...(patch.separate_backing !== undefined ? { separate_backing: patch.separate_backing } : {}),
            ...(patch.backing_output !== undefined ? { backingOutput: patch.backing_output } : {}),
            downloadUrl: null,
            threemfDiskPath: null,
            generateWarnings: [],
          });
          lastPlatePresetKey = capturePlatePresetKey(
            useConverterStore.getState(),
            useSettingsStore.getState(),
          );
        } finally {
          internalPortLoadDepth -= 1;
        }
      });
    },
    applyGlobalPrintWidth(widthMm: number): Promise<boolean> {
      return perform(async () => {
        if (!Number.isFinite(widthMm) || widthMm < 10 || widthMm > 500) {
          throw new Error("Invalid print width");
        }
        if (bridge.activeObjectId !== null) {
          await bridge.flush();
        }
        const rounded = Math.round(widthMm * 100) / 100;
        const currentDoc = project.getState().document;
        if (currentDoc.objects.length > 0) {
          const commands: ProjectCommand[] = currentDoc.objects.map((object) =>
            transformCommand(object, { widthMm: rounded }),
          );
          project.getState().execute({ type: "transaction", commands });
        }

        localInvalidationRevision += 1;
        if (ui.getState().plateExport) {
          artifactExternallyInvalidated = true;
          ui.setState({ plateExportStale: true });
        }

        const updatedDoc = project.getState().document;
        const activeId = bridge.activeObjectId ?? project.getState().selectedObjectId;
        const activeObj = activeId
          ? (updatedDoc.objects.find((item) => item.id === activeId) ?? null)
          : null;
        internalPortLoadDepth += 1;
        try {
          useConverterStore.setState({
            target_width_mm: activeObj ? activeObj.transform.widthMm : rounded,
            ...(activeObj ? { target_height_mm: activeObj.transform.heightMm } : {}),
            downloadUrl: null,
            threemfDiskPath: null,
            generateWarnings: [],
          });
          lastPlatePresetKey = capturePlatePresetKey(
            useConverterStore.getState(),
            useSettingsStore.getState(),
          );
        } finally {
          internalPortLoadDepth -= 1;
        }
      });
    },
    updatePlateViewDisplay(patch: Partial<PlateViewDisplaySettings>): boolean {
      const currentDoc = project.getState().document;
      const command = buildSetPlateViewDisplayCommand(currentDoc, patch);
      project.getState().execute(command);
      return project.getState().document !== currentDoc;
    },
  };
  return workspace;
}

let workspace: ReturnType<typeof createProjectWorkspace> | undefined;
export function getProjectWorkspace() {
  if (!workspace) {
    workspace = createProjectWorkspace();
    import.meta.hot?.dispose(() => {
      workspace?.disposeRuntime();
    });
  }
  return workspace;
}

export function importProjectImages(files: File[]): Promise<boolean> {
  return getProjectWorkspace().importFiles(files);
}
