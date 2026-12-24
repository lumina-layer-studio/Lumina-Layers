import type { ConverterRecipe } from "../recipe/types";
import type { ConverterState } from "../stores/converter/types";
import type { SettingsState } from "../stores/settingsStore";
import type { WorkshopRecipeSource } from "../workshop/types";
import {
  joinConverterSettings,
  splitConverterSettings,
  type PlateConverterSettings,
} from "./converterSettings";
import {
  INHERITABLE_PARAM_KEYS,
  resolveEffectiveObjectParamsForObject,
} from "./effectiveObjectParams";
import type { createProjectStore } from "./store";
import { freezeTree } from "./store";
import { ProjectAssets } from "./importFiles";
import type { InheritableObjectSettings, ObjectDocument, ProjectDocument } from "./types";

export type PlateExportRuntimeSettings = Pick<
  SettingsState,
  | "printerModel"
  | "slicerSoftware"
  | "nozzleSize"
  | "deviceProfileId"
  | "buildPlateId"
  | "custom3mfTemplateId"
  | "svgPixelsPerMm"
  | "materialDeltaE00Tolerance"
  | "enableBaseLayerHeightModifier"
  | "enableWipeTowerAutoPlacement"
  | "enableSolverCacheGridSelection"
  | "solverCacheGridResolution"
  | "enableSmoothVectorPreview"
  | "theme"
> & {
  processPresetId?: string | null;
  processSettingsOverrides?: Record<string, string> | null;
};

export type PlateExportCatalogSnapshot = Pick<
  ConverterState,
  | "lutListFull"
  | "legacyCatalogGroups"
  | "nativeBrandGroups"
  | "bedSizes"
>;

export interface PlateExportRuntimeContext {
  settings: PlateExportRuntimeSettings;
  catalog: PlateExportCatalogSnapshot;
}

export interface CapturedEditor {
  recipe: ConverterRecipe;
  workingFile: File;
  originalFile?: File;
  heightmapFile: File | null;
  editorFile: File | null;
  workshopSource: WorkshopRecipeSource | null;
  /** Recheck after asynchronous hashing, before committing or switching. */
  isCurrent: () => boolean;
}

export interface EditorInput {
  recipe: ConverterRecipe;
  originalFile: File;
  workingFile: File;
  heightmapFile: File | null;
  editorFile: File | null;
  workshopSource: WorkshopRecipeSource | null;
}

export interface EditorPort<Prepared> {
  capture: () => Promise<CapturedEditor>;
  /** Decode and validate without changing the currently displayed editor. */
  prepare: (input: EditorInput) => Promise<Prepared>;
  load: (prepared: Prepared) => void;
  /** Capture shared plate-level converter settings when no object is actively bound. */
  capturePlateSettings?: () => PlateConverterSettings;
  /** Freeze runtime export settings and catalogs once when capturing a whole-plate snapshot. */
  captureRuntimeContext?: () => PlateExportRuntimeContext;
}

export interface PlateEditorSnapshot {
  id: string;
  projectEpoch: number;
  document: ProjectDocument;
  objects: { objectId: string; generation: number; input: EditorInput }[];
  runtimeContext?: PlateExportRuntimeContext;
}

/** Serial adapter around the existing confirmed editor checkpoint protocol. */
export class ProjectEditorBridge<Prepared> {
  private activeId: string | null = null;
  private busy = false;

  constructor(
    private readonly store: ReturnType<typeof createProjectStore>,
    private readonly assets: ProjectAssets,
    private readonly port: EditorPort<Prepared>,
  ) {}

  get activeObjectId(): string | null { return this.activeId; }
  get isBusy(): boolean { return this.busy; }

  /** Used only after the current editor's original source has been adopted. */
  bindCurrentObject(objectId: string): void {
    if (this.busy) throw new Error("Editor transition is already in progress");
    this.store.getState().select(objectId);
    this.activeId = objectId;
  }

  clearBinding(): void {
    if (this.busy) throw new Error("Editor transition is already in progress");
    this.activeId = null;
    this.store.getState().select(null);
  }

  private input(document: ProjectDocument, objectId: string): EditorInput {
    const object = document.objects.find(item => item.id === objectId);
    if (!object) throw new Error("Object no longer exists");
    return {
      recipe: joinConverterSettings(object, document.plate),
      originalFile: this.assets.get(document.sources.find(source => source.id === object.sourceId)!.sha256),
      workingFile: this.assets.get(object.workingImage.assetId),
      heightmapFile: object.converterSettings?.heightmapAssetId ? this.assets.get(object.converterSettings.heightmapAssetId) : null,
      editorFile: object.editorCheckpointAssetId ? this.assets.get(object.editorCheckpointAssetId) : null,
      workshopSource: object.converterSettings?.workshopSource ?? null,
    };
  }

  private async captureActive(): Promise<(() => boolean) | null> {
    if (this.activeId === null) {
      const plateSettings = this.port.capturePlateSettings?.();
      if (plateSettings) {
        const before = this.store.getState();
        if (
          JSON.stringify(plateSettings) !==
          JSON.stringify(before.document.plate.converterSettings)
        ) {
          this.store.getState().execute({
            type: "set-plate",
            plate: { ...before.document.plate, converterSettings: plateSettings },
          });
        }
      }
      return null;
    }
    const before = this.store.getState();
    const object = before.document.objects.find(item => item.id === this.activeId);
    if (!object) throw new Error("Active editor object no longer exists");
    const captured = await this.port.capture();
    if (captured.originalFile) {
      const originalHash = await this.assets.add(captured.originalFile);
      if (before.document.sources.find(source => source.id === object.sourceId)?.sha256 !== originalHash) {
        throw new Error("The editor source changed outside the current project object");
      }
    }
    const [workingId, heightmapId, checkpointId] = await Promise.all([
      this.assets.add(captured.workingFile),
      captured.heightmapFile ? this.assets.add(captured.heightmapFile) : Promise.resolve(null),
      captured.editorFile ? this.assets.add(captured.editorFile) : Promise.resolve(null),
    ]);
    if (!captured.isCurrent() || this.store.getState().document !== before.document ||
        this.store.getState().projectEpoch !== before.projectEpoch) {
      throw new Error("Editor changed while capturing the object");
    }
    const settings = splitConverterSettings(captured.recipe);
    const workingChanged = object.workingImage.assetId !== workingId;
    if (workingChanged && object.colorEdits.length > 0) {
      throw new Error("Working image change requires mapping the object's color masks");
    }
    let nextParameterOverrides = object.parameterOverrides
      ? { ...object.parameterOverrides }
      : undefined;
    if (before.document.plate.globalObjectDefaults !== undefined) {
      const prevEffective = resolveEffectiveObjectParamsForObject(
        object,
        before.document.plate,
      ).values;
      const capturedInheritable: Partial<InheritableObjectSettings> = {
        modeling_mode: captured.recipe.base.modeling_mode,
        quantize_colors: captured.recipe.base.quantize_colors,
        ...(captured.recipe.base.quantize_colors_unlocked !== undefined
          ? { quantize_colors_unlocked: captured.recipe.base.quantize_colors_unlocked }
          : {}),
        enable_cleanup: captured.recipe.base.enable_cleanup,
        hue_enable: captured.recipe.base.hue_enable,
        ...(captured.recipe.base.use_lut_constrained !== undefined
          ? { use_lut_constrained: captured.recipe.base.use_lut_constrained }
          : {}),
        ...(captured.recipe.base.auto_dynamic_range !== undefined
          ? { auto_dynamic_range: captured.recipe.base.auto_dynamic_range }
          : {}),
        ...(captured.recipe.base.high_precision_3d_preview !== undefined
          ? { high_precision_3d_preview: captured.recipe.base.high_precision_3d_preview }
          : {}),
        chroma_gate: captured.recipe.base.chroma_gate,
        ...(captured.recipe.base.svg_pixels_per_mm !== undefined
          ? { svg_pixels_per_mm: captured.recipe.base.svg_pixels_per_mm }
          : {}),
        ...(captured.recipe.base.svg_hole_compensation_enabled !== undefined
          ? { svg_hole_compensation_enabled: captured.recipe.base.svg_hole_compensation_enabled }
          : {}),
        ...(captured.recipe.base.svg_hole_max_area_mm2 !== undefined
          ? { svg_hole_max_area_mm2: captured.recipe.base.svg_hole_max_area_mm2 }
          : {}),
        ...(captured.recipe.base.svg_hole_max_width_mm !== undefined
          ? { svg_hole_max_width_mm: captured.recipe.base.svg_hole_max_width_mm }
          : {}),
        enable_outline: captured.recipe.outline.enable_outline,
        outline_width: captured.recipe.outline.outline_width,
      };
      for (const key of INHERITABLE_PARAM_KEYS) {
        const nextVal = capturedInheritable[key];
        if (nextVal !== undefined && !Object.is(nextVal, prevEffective[key])) {
          nextParameterOverrides = {
            ...(nextParameterOverrides ?? {}),
            [key]: nextVal,
          };
        }
      }
    }
    const changes: Partial<ObjectDocument> = {
      transform: { ...object.transform, widthMm: captured.recipe.base.target_width_mm, heightMm: captured.recipe.base.target_height_mm },
      outline: {
        enabled: captured.recipe.outline.enable_outline,
        widthMm: captured.recipe.outline.outline_width,
        throughBacking: captured.recipe.outline.outline_through_backing === true,
        innerEnabled: captured.recipe.outline.enable_inner_outline ?? captured.recipe.outline.enable_outline,
        innerWidthMm: captured.recipe.outline.inner_outline_width ?? captured.recipe.outline.outline_width,
      },
      workingImage: { assetId: workingId, revision: object.workingImage.revision + (workingChanged ? 1 : 0) },
      editorCheckpointAssetId: checkpointId,
      converterSettings: { ...settings.object, heightmapAssetId: heightmapId,
        workshopSource: structuredClone(captured.workshopSource) },
      ...(nextParameterOverrides !== undefined ? { parameterOverrides: nextParameterOverrides } : {}),
    };
    this.store.getState().execute({ type: "transaction", commands: [
      { type: "set-plate", plate: { ...before.document.plate, converterSettings: settings.plate } },
      { type: "edit-object", objectId: object.id, changes },
    ] });
    return captured.isCurrent;
  }

  async flush(): Promise<void> {
    if (this.busy) throw new Error("Editor transition is already in progress");
    this.busy = true;
    try { await this.captureActive(); } finally { this.busy = false; }
  }

  /** Capture confirmed inputs without loading any other object into the editor. */
  async capturePlate(): Promise<PlateEditorSnapshot> {
    if (this.busy) throw new Error("Editor transition is already in progress");
    this.busy = true;
    const projectEpoch = this.store.getState().projectEpoch;
    try {
      const stillCurrent = await this.captureActive();
      if (stillCurrent && !stillCurrent()) throw new Error("Editor changed before capturing the plate");
      const state = this.store.getState();
      if (state.projectEpoch !== projectEpoch) throw new Error("Project changed before capturing the plate");
      const objects = state.document.objects.filter(object => object.placement === "plate");
      if (objects.length === 0) throw new Error("The plate has no objects to generate");
      // Resolve and retain File objects now: opening another project can replace
      // the asset map while a generation is still reading this snapshot.
      const runtimeContext = this.port.captureRuntimeContext
        ? structuredClone(this.port.captureRuntimeContext())
        : undefined;
      return freezeTree({
        id: crypto.randomUUID(), projectEpoch: state.projectEpoch, document: state.document,
        objects: objects.map(object => ({
          objectId: object.id, generation: state.generations[object.id],
          input: { ...this.input(state.document, object.id),
            workshopSource: structuredClone(object.converterSettings?.workshopSource ?? null) },
        })),
        ...(runtimeContext ? { runtimeContext } : {}),
      });
    } finally { this.busy = false; }
  }

  async activate(objectId: string): Promise<void> {
    if (this.busy) throw new Error("Editor transition is already in progress");
    if (objectId === this.activeId) return;
    if (!this.store.getState().document.objects.some(object => object.id === objectId)) {
      throw new Error("Object no longer exists");
    }
    this.busy = true;
    try {
      const stillCurrent = await this.captureActive();
      const captured = this.store.getState();
      const target = await this.port.prepare(this.input(captured.document, objectId));
      // Prepare the rollback from persistent content, never copy a session ID.
      const rollback = this.activeId === null ? null : await this.port.prepare(this.input(captured.document, this.activeId));
      if (this.store.getState().document !== captured.document || this.store.getState().projectEpoch !== captured.projectEpoch ||
          (stillCurrent && !stillCurrent())) throw new Error("Project changed while switching objects");
      try { this.port.load(target); }
      catch (error) {
        if (rollback !== null) this.port.load(rollback);
        throw error;
      }
      this.activeId = objectId;
      this.store.getState().select(objectId);
    } finally { this.busy = false; }
  }
}
