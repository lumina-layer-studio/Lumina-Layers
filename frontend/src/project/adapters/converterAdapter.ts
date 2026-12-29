import {
  convertPreview, getEditorSelection, mutateFreeColors, recomputeModelSurfaceCandidates, restoreEditorProject,
  selectModelSurface, uploadCloisonneWireMap, uploadHeightmap, uploadModelSurface,
} from "../../api/converter";
import { tRuntime } from "../../i18n/runtime";
import { closeSession } from "../../api/session";
import type { LutInfo, NativeBrandGroup } from "../../api/types";
import { buildFullRecipe, buildRecipeAssets, exportConverterRecipe } from "../../recipe/exportRecipe";
import { restoreConverterRecipe } from "../../recipe/importRecipe";
import { migrateRecipe } from "../../recipe/migration";
import type { ConverterRecipe } from "../../recipe/types";
import { DEFAULT_STATE, useConverterStore, converterDocumentHistory } from "../../stores/converter";
import { editorCommitResultStateFromResponse, selectionStateFromDocument } from "../../stores/converter/editorState";
import {
  captureProjectSettings, converterSourceKey, projectMaterialNames, PROJECT_SETTING_KEYS, resolveConverterSettings,
  type ProjectConverterSettings,
} from "../../stores/converter/project";
import { previewResultState } from "../../stores/converter/previewResult";
import { startPublishedPreviewGlb } from "../../stores/converter/previewArtifacts";
import { externalSpoolPaletteKey } from "../../stores/converter/nativeMaterialSelection";
import { editorMutationPending } from "../../stores/converter/editorRuntime";
import { ensureWorkshopV3Bootstrapped } from "../../workshop/v3/bootstrap";
import { evaluateWorkshopFormExportGuard } from "../../workshop/v3/workflowBridge";
import { buildPreviewParamsWithWorkshopForm } from "../../stores/converter/requests";
import { buildConversionSourceParams } from "../../stores/converter/sources";
import type { ConverterState } from "../../stores/converter/types";
import { DEFAULT_SETTINGS, migrateLegacyMaterialToleranceSetting, useSettingsStore, withExternalSpoolSelection } from "../../stores/settingsStore";
import { rememberDerivedImageSource, resolveSourceFile } from "../../utils/sourceFileOrigins";
import { getSvgImageRotation, restoreSvgImageRotation, SVG_ROTATION_MODEL_VERSION, type ImageRotationDegrees } from "../../utils/imageRotation";
import { projectFile } from "../assets";
import { sha256Hex } from "../hash";
import { createProjectAsset, newProjectIdentity } from "../identity";
import { captureConverterResources, captureProjectTemplate, restoreProjectTemplate, validateProjectMaterials } from "../resources";
import type { JsonObject, ProjectAsset, ProjectSnapshot, WorkflowDocument } from "../types";
import { assertRestoreIsCurrent, type PreparedProjectRestore, type ProjectAdapter, type ProjectRestoreContext } from "./types";
import { legacyConverterPayload, legacyHasOrderedEdits, replayLegacyConverter } from "./legacyConverter";

const KIND = "converter";
const SCHEMA = 2;
const fileSha256Cache = new WeakMap<File, Promise<string>>();

function rememberFileSha256(file: File, buffer?: ArrayBuffer): Promise<string> {
  const cached = fileSha256Cache.get(file);
  if (cached) return cached;
  const source = buffer ? Promise.resolve(buffer) : file.arrayBuffer();
  const guarded = source
    .then((bytes) => sha256Hex(bytes))
    .catch((error) => {
      if (fileSha256Cache.get(file) === guarded) {
        fileSha256Cache.delete(file);
      }
      throw error;
    });
  fileSha256Cache.set(file, guarded);
  return guarded;
}

export function getCachedFileSha256(file: File): Promise<string> {
  return rememberFileSha256(file);
}

async function cachedFileAsset(
  id: string,
  file: File,
  role: "asset" | "resource" = "asset",
): Promise<ProjectAsset> {
  const buffer = await file.arrayBuffer();
  const sha256 = await rememberFileSha256(file, buffer);
  return createProjectAsset(
    id,
    new Uint8Array(buffer),
    file.type || "application/octet-stream",
    file.name,
    role,
    sha256,
  );
}

export interface ModelSurfaceSelectionSeed {
  version: 1;
  mode: "candidate" | "face";
  seedFaceIndex: number;
  candidateId: string | null;
  angleToleranceDeg: number;
  planeToleranceMm: number;
  includeSamePlaneDisconnected?: boolean;
  expectedFaceCount?: number;
  expectedAreaMm2?: number;
  expectedNormal?: [number, number, number];
  expectedPlaneOrigin?: [number, number, number];
}

export interface ConverterPayload {
  recipe: ConverterRecipe;
  packedMaterialNames?: string[];
  settings: ProjectConverterSettings;
  files: { primary: string | null; original: string | null; heightmap: string | null; wireMap?: string | null; editor: string | null; lut: string | null; materials: string | null; model: string | null; template: string | null; batch: string[] };
  model: {
    enabled: boolean;
    faceIndex: number | null;
    rotation: ConverterState["modelSurfaceModelRotation"];
    placement: ConverterState["modelSurfacePlacement"];
    angleToleranceDeg?: number;
    planeToleranceMm?: number;
    selectionSeed?: ModelSurfaceSelectionSeed | null;
  };
  nativeBrand: NativeBrandGroup | null;
  editor: { hadPreview: boolean; batchMode: boolean; enableCrop: boolean; brushSizePx: number; colorRangeTolerance: number; preferredSizeAxis: "width" | "height"; selectionTool: ConverterState["selectionTool"] };
  workshopSource: ConverterState["workshopSource"];
  workshopForm?: ConverterState["workshopForm"];
  imageRotations?: Record<string, { version: typeof SVG_ROTATION_MODEL_VERSION; source: string; degrees: ImageRotationDegrees }>;
}

type PreparedConverter = PreparedProjectRestore & {
  state: ConverterState;
  freshSessionId: string | null;
  templateSessionId: string | null;
  submittedSmooth: boolean | null;
};

function json<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function asFiniteVec3(value: unknown): [number, number, number] | undefined {
  if (!Array.isArray(value) || value.length !== 3) return undefined;
  const nums = value.map((item) => Number(item));
  return nums.every((n) => Number.isFinite(n))
    ? [nums[0], nums[1], nums[2]]
    : undefined;
}

function selectedFaceIndex(state: ConverterState): number | null {
  const selection = state.modelSurfaceSelection;
  const rawSeed = selection?.seed_face_index ?? selection?.face_index ?? selection?.faceIndex;
  if (typeof rawSeed === "number" && Number.isSafeInteger(rawSeed) && rawSeed >= 0) {
    return rawSeed;
  }
  const indices = selection?.face_indices ?? selection?.faceIndices;
  const fallback = Array.isArray(indices) ? indices[0] : null;
  return typeof fallback === "number" && Number.isSafeInteger(fallback) && fallback >= 0 ? fallback : null;
}

function captureSelectionSeed(state: ConverterState): ModelSurfaceSelectionSeed | null {
  const selection = state.modelSurfaceSelection;
  if (!selection) return null;
  const rawSeed = selection.seed_face_index;
  if (typeof rawSeed !== "number" || !Number.isSafeInteger(rawSeed) || rawSeed < 0) {
    return null;
  }
  const candidateId =
    typeof selection.candidate_id === "string" && selection.candidate_id.length > 0
      ? selection.candidate_id
      : null;
  const mode: "candidate" | "face" =
    selection.seed_mode === "candidate" || (selection.seed_mode !== "face" && candidateId !== null)
      ? "candidate"
      : "face";
  const angleToleranceDeg =
    typeof selection.angle_tolerance_deg === "number" && Number.isFinite(selection.angle_tolerance_deg)
      ? selection.angle_tolerance_deg
      : state.modelSurfaceAngleToleranceDeg;
  const planeToleranceMm =
    typeof selection.plane_tolerance_mm === "number" && Number.isFinite(selection.plane_tolerance_mm)
      ? selection.plane_tolerance_mm
      : state.modelSurfacePlaneToleranceMm;
  const expectedFaceCount =
    typeof selection.face_count === "number" && Number.isSafeInteger(selection.face_count)
      ? selection.face_count
      : undefined;
  const expectedAreaMm2 =
    typeof selection.area_mm2 === "number" && Number.isFinite(selection.area_mm2)
      ? selection.area_mm2
      : undefined;
  const expectedNormal = asFiniteVec3(selection.normal);
  const expectedPlaneOrigin = asFiniteVec3(selection.plane_origin);
  return {
    version: 1,
    mode,
    seedFaceIndex: rawSeed,
    candidateId,
    angleToleranceDeg,
    planeToleranceMm,
    includeSamePlaneDisconnected: selection.include_same_plane_disconnected === true,
    ...(expectedFaceCount !== undefined ? { expectedFaceCount } : {}),
    ...(expectedAreaMm2 !== undefined ? { expectedAreaMm2 } : {}),
    ...(expectedNormal ? { expectedNormal } : {}),
    ...(expectedPlaneOrigin ? { expectedPlaneOrigin } : {}),
  };
}

function restoredSelectionMatchesSeed(
  selection: Record<string, unknown>,
  seed: ModelSurfaceSelectionSeed,
): boolean {
  if (seed.expectedFaceCount !== undefined && selection.face_count !== seed.expectedFaceCount) return false;
  if (seed.expectedNormal) {
    const actualNormal = asFiniteVec3(selection.normal);
    if (!actualNormal) return false;
    const dot =
      actualNormal[0] * seed.expectedNormal[0] +
      actualNormal[1] * seed.expectedNormal[1] +
      actualNormal[2] * seed.expectedNormal[2];
    if (dot < 0.99) return false;
  }
  if (seed.expectedAreaMm2 !== undefined) {
    const actualArea = Number(selection.area_mm2);
    if (
      !Number.isFinite(actualArea) ||
      Math.abs(actualArea - seed.expectedAreaMm2) > Math.max(0.5, seed.expectedAreaMm2 * 0.05)
    ) {
      return false;
    }
  }
  if (seed.expectedPlaneOrigin) {
    const actualOrigin = asFiniteVec3(selection.plane_origin);
    if (!actualOrigin) return false;
    const dist = Math.hypot(
      actualOrigin[0] - seed.expectedPlaneOrigin[0],
      actualOrigin[1] - seed.expectedPlaneOrigin[1],
      actualOrigin[2] - seed.expectedPlaneOrigin[2],
    );
    if (dist > 1.0) return false;
  }
  return true;
}

function portableNativeBrand(state: ConverterState): NativeBrandGroup | null {
  const brand = state.nativeBrandGroups.find((item) => item.brand_key === state.selectedNativeBrandKey);
  return brand ? {
    ...brand,
    db_options: brand.db_options.map(({ name, color_mode }) => ({ name, color_mode, path: "" })),
    package_name: brand.package_name ? brand.package_name.split(/[\\/]/).pop() : null,
    model_name: brand.model_name ? brand.model_name.split(/[\\/]/).pop() : null,
  } : null;
}

function payloadOf(document: WorkflowDocument): ConverterPayload {
  if (document.kind !== KIND || ![1, SCHEMA].includes(document.schemaVersion)) throw new Error("Unsupported converter project version");
  let value = document.schemaVersion === 1 ? legacyConverterPayload(document) : document.payload as unknown as ConverterPayload;
  if (!value.recipe || !value.files || !value.model || !value.editor || !value.settings || !Array.isArray(value.files.batch)) {
    throw new Error("Converter project is incomplete");
  }
  for (const ref of [...Object.values(value.files).filter((ref) => !Array.isArray(ref)), ...value.files.batch]) {
    if (ref !== null && (typeof ref !== "string" || !document.resourceRefs.includes(ref))) throw new Error("Invalid converter resource reference");
  }
  if (value.imageRotations !== undefined) {
    if (!value.imageRotations || typeof value.imageRotations !== "object" || Array.isArray(value.imageRotations)) throw new Error("Invalid SVG rotation source");
    const imageRefs = new Set([value.files.primary, ...value.files.batch]);
    for (const [ref, rotation] of Object.entries(value.imageRotations)) {
      if (!imageRefs.has(ref) || !rotation || rotation.version !== SVG_ROTATION_MODEL_VERSION || typeof rotation.source !== "string"
        || rotation.source === ref || !document.resourceRefs.includes(rotation.source)
        || ![90, 180, 270].includes(rotation.degrees)) throw new Error("Invalid SVG rotation source");
    }
  }
  value = { ...value, settings: migrateLegacyMaterialToleranceSetting(value.settings) as ProjectConverterSettings };
  for (const key of PROJECT_SETTING_KEYS) {
    const actual = value.settings[key];
    const expected = DEFAULT_SETTINGS[key];
    if (key === "custom3mfTemplateId" && (actual === null || typeof actual === "string")) continue;
    if (typeof actual !== typeof expected || (typeof actual === "number" && !Number.isFinite(actual))) throw new Error(`Invalid project setting: ${key}`);
  }
  if (!["0.2", "0.25", "0.4"].includes(value.settings.nozzleSize)) throw new Error("Invalid project nozzle size");
  for (const number of [...Object.values(value.model.rotation), ...Object.values(value.model.placement).filter((v) => typeof v === "number")]) {
    if (typeof number !== "number" || !Number.isFinite(number)) throw new Error("Invalid model placement");
  }
  if (value.model.faceIndex !== null && (!Number.isSafeInteger(value.model.faceIndex) || value.model.faceIndex < 0)) throw new Error("Invalid model face");
  return value;
}

async function capture(options: { allowGenerating?: boolean } = {}) {
  const { state, editorFile } = await useConverterStore.getState().prepareRecipeExport();
  if (state.isLoading || (!options.allowGenerating && (state.isGenerating || state.batchLoading)) || state.isCropping || state.modelSurfaceLoading || state.modelSurfaceSelecting) {
    throw new Error("Wait for the current operation before saving the project");
  }
  const settings = resolveConverterSettings(state, useSettingsStore.getState());
  const resources = await captureConverterResources(state);
  const original = resolveSourceFile(state.imageFile);
  const assets: ProjectAsset[] = [];
  async function add(name: string, file: File | null, resource = false): Promise<string | null> {
    if (!file) return null;
    const asset = await cachedFileAsset(`converter.${name}`, file, resource ? "resource" : "asset");
    assets.push(asset);
    return asset.assetId;
  }
  const files: ConverterPayload["files"] = {
    primary: await add("image", state.imageFile),
    original: await add("original", original !== state.imageFile ? original : null),
    heightmap: await add("heightmap", state.heightmapFile),
    ...(state.cloisonneWireMapFile ? { wireMap: await add("wire-map", state.cloisonneWireMapFile) } : {}),
    editor: await add("editor", editorFile),
    lut: await add("lut", resources.lut, true),
    materials: await add("materials", resources.materials, true),
    model: await add("model", state.modelSurfaceFile),
    template: await add("template", await captureProjectTemplate(settings.custom3mfTemplateId), true),
    batch: [],
  };
  for (const [index, file] of state.batchFiles.entries()) files.batch.push((await add(`batch-${index}`, file))!);
  const images: Array<[string, File]> = state.batchFiles.map((file, index) => [files.batch[index], file]);
  if (files.primary && state.imageFile) images.push([files.primary, state.imageFile]);
  const sourceRefs = new Map(images.map(([ref, file]) => [file, ref]));
  if (files.original && original) sourceRefs.set(original, files.original);
  const imageRotations: NonNullable<ConverterPayload["imageRotations"]> = {};
  for (const [ref, file] of images) {
    const rotation = getSvgImageRotation(file);
    if (!rotation || rotation.degrees === 0) continue;
    let source = sourceRefs.get(rotation.source);
    if (!source) {
      source = (await add(`rotation-source-${sourceRefs.size}`, rotation.source))!;
      sourceRefs.set(rotation.source, source);
    }
    imageRotations[ref] = { version: SVG_ROTATION_MODEL_VERSION, source, degrees: rotation.degrees };
  }
  const payload: ConverterPayload = {
    recipe: exportConverterRecipe(state, settings),
    ...(resources.materials ? { packedMaterialNames:
      resources.materials === state.projectMaterialArchiveFile && Array.isArray(state.projectSourceKey)
        ? state.projectSourceKey : projectMaterialNames(state) } : {}),
    settings: { ...captureProjectSettings(settings), custom3mfTemplateId: files.template ? null : settings.custom3mfTemplateId }, files,
    model: {
      enabled: state.modelSurfaceEnabled,
      faceIndex: selectedFaceIndex(state),
      rotation: state.modelSurfaceModelRotation,
      placement: state.modelSurfacePlacement,
      angleToleranceDeg: state.modelSurfaceAngleToleranceDeg,
      planeToleranceMm: state.modelSurfacePlaneToleranceMm,
      selectionSeed: captureSelectionSeed(state),
    },
    nativeBrand: portableNativeBrand(state),
    editor: { hadPreview: Boolean(state.sessionId), batchMode: state.batchMode, enableCrop: state.enableCrop, brushSizePx: state.brushSizePx, colorRangeTolerance: state.colorRangeTolerance, preferredSizeAxis: state.preferredSizeAxis, selectionTool: state.selectionTool },
    workshopSource: state.workshopSource,
    ...(state.workshopForm ? { workshopForm: state.workshopForm } : {}),
    ...(Object.keys(imageRotations).length ? { imageRotations } : {}),
  };
  return {
    document: { documentId: "converter.main", kind: KIND, schemaVersion: SCHEMA, payload: json(payload) as unknown as JsonObject, inputRevisionIds: [], resourceRefs: assets.map((asset) => asset.assetId), requiredCapabilities: ["converter.recipe-v5"] },
    assets,
    nameHint: (state.imageFile ?? state.modelSurfaceFile ?? state.batchFiles[0])?.name.replace(/\.[^.]+$/, ""),
  };
}

async function prepareRestore(snapshot: ProjectSnapshot, context: ProjectRestoreContext): Promise<PreparedConverter> {
  assertRestoreIsCurrent(context);
  const document = Object.values(snapshot.documents).find((item) => item.kind === KIND);
  if (!document) throw new Error("Converter document is missing");
  const payload = payloadOf(document);
  const files = payload.files;
  const imageFiles = new Map<string, File>();
  const imageFile = (ref: string | null): File | null => {
    if (!ref) return null;
    if (!imageFiles.has(ref)) imageFiles.set(ref, projectFile(snapshot, ref)!);
    return imageFiles.get(ref)!;
  };
  const image = imageFile(files.primary);
  for (const [ref, rotation] of Object.entries(payload.imageRotations ?? {})) {
    await restoreSvgImageRotation(imageFile(ref)!, imageFile(rotation.source)!, rotation.degrees);
    assertRestoreIsCurrent(context);
  }
  const heightmap = projectFile(snapshot, files.heightmap);
  const wireMap = projectFile(snapshot, files.wireMap);
  const editorFile = projectFile(snapshot, files.editor);
  const lut = projectFile(snapshot, files.lut);
  const materials = projectFile(snapshot, files.materials);
  const model = projectFile(snapshot, files.model);
  const previous = useConverterStore.getState();
  let state: ConverterState = { ...DEFAULT_STATE };
  // Even empty/model-only drafts use the canonical recipe mapping; the temporary
  // empty source is never published as artwork or added to the archive.
  const recipe = migrateRecipe(await buildFullRecipe(
    payload.recipe, { width: 1, height: 1, mime_type: "image/png" },
    await buildRecipeAssets(image ?? new File([], "draft.png", { type: "image/png" }), heightmap, editorFile, wireMap), payload.workshopSource,
  ));
  const names = [...new Set([payload.recipe.base.lut.name, ...(payload.recipe.source?.selected_legacy_lut_names ?? [])])];
  const luts: LutInfo[] = lut ? names.map((name) => ({ name, color_mode: payload.recipe.base.lut.color_mode as LutInfo["color_mode"], path: "" })) : previous.lutListFull;
  const restored = restoreConverterRecipe(recipe, luts);
  state = {
    ...state, ...restored.state,
    imageFile: image, heightmapFile: heightmap, cloisonneWireMapFile: wireMap,
    projectSettings: {
      ...captureProjectSettings({ ...DEFAULT_SETTINGS, ...payload.settings }),
      externalSpoolSelections: withExternalSpoolSelection(
        externalSpoolPaletteKey({ ...state, ...restored.state }), recipe.recipe.converter?.device.external_spool_material,
      ),
    },
    projectLutFile: lut, projectMaterialArchiveFile: materials,
    batchFiles: files.batch.map((id) => imageFile(id)!),
    batchMode: payload.editor.batchMode,
    enableCrop: payload.editor.enableCrop, brushSizePx: payload.editor.brushSizePx,
    colorRangeTolerance: payload.editor.colorRangeTolerance,
    preferredSizeAxis: payload.editor.preferredSizeAxis,
    selectionTool: payload.editor.selectionTool,
    aspectRatio: payload.recipe.base.target_width_mm / payload.recipe.base.target_height_mm,
    conversionParameterContext: "project",
    nativeBrandGroups: payload.nativeBrand ? [payload.nativeBrand] : previous.nativeBrandGroups,
    lutList: [...new Set([...previous.lutList, ...luts.map((item) => item.name)])],
    lutListFull: [...previous.lutListFull.filter((item) => !lut || !names.includes(item.name)), ...(lut ? luts : [])],
    bedSizes: previous.bedSizes,
    modelSurfaceEnabled: payload.model.enabled,
    modelSurfaceFile: model, modelSurfacePlacement: payload.model.placement, modelSurfaceModelRotation: payload.model.rotation,
    workshopForm: payload.workshopForm ?? null,
    modelSurfaceAngleToleranceDeg:
      typeof payload.model.selectionSeed?.angleToleranceDeg === "number" &&
      Number.isFinite(payload.model.selectionSeed.angleToleranceDeg)
        ? payload.model.selectionSeed.angleToleranceDeg
        : typeof payload.model.angleToleranceDeg === "number" &&
          Number.isFinite(payload.model.angleToleranceDeg)
          ? payload.model.angleToleranceDeg
          : DEFAULT_STATE.modelSurfaceAngleToleranceDeg,
    modelSurfacePlaneToleranceMm:
      typeof payload.model.selectionSeed?.planeToleranceMm === "number" &&
      Number.isFinite(payload.model.selectionSeed.planeToleranceMm)
        ? payload.model.selectionSeed.planeToleranceMm
        : typeof payload.model.planeToleranceMm === "number" &&
          Number.isFinite(payload.model.planeToleranceMm)
          ? payload.model.planeToleranceMm
          : DEFAULT_STATE.modelSurfacePlaneToleranceMm,
  };
  state.projectSourceKey = materials && Array.isArray(payload.packedMaterialNames)
    && payload.packedMaterialNames.every(name => typeof name === "string")
    ? [...new Set([...payload.packedMaterialNames, ...projectMaterialNames(state)])] : converterSourceKey(state);
  if (document.schemaVersion === 1 && legacyHasOrderedEdits(document)) {
    state.replacement_regions = []; state.colorRemapMap = {}; state.recipe_overrides = [];
  }
  let freshSessionId: string | null = null;
  let templateSessionId: string | null = null;
  let submittedSmooth: boolean | null = null;
  try {
    if (materials && (!image || !payload.editor.hadPreview) && state.selectedMaterialDirNames.length) {
      await validateProjectMaterials(materials, projectMaterialNames(state));
      assertRestoreIsCurrent(context);
    }
    const template = projectFile(snapshot, files.template ?? null);
    if (template) {
      const restored = await restoreProjectTemplate(template);
      templateSessionId = restored.session_id;
      state.projectResourceSessionIds = [templateSessionId];
      state.projectSettings = { ...state.projectSettings!, custom3mfTemplateId: restored.template_id };
    }
    if (model) {
      const upload = await uploadModelSurface(model);
      assertRestoreIsCurrent(context);
      state.modelSurfaceModelFileId = upload.model_file_id;
      state.modelSurfaceSummary = upload.summary;
      state.modelSurfaceCandidates = upload.surface_candidates;
      state.modelSurfaceWarnings = upload.warnings;
      const restoredAngle = state.modelSurfaceAngleToleranceDeg;
      const restoredPlane = state.modelSurfacePlaneToleranceMm;
      const hasCustomTolerance =
        restoredAngle !== DEFAULT_STATE.modelSurfaceAngleToleranceDeg ||
        restoredPlane !== DEFAULT_STATE.modelSurfacePlaneToleranceMm;
      if (hasCustomTolerance) {
        const recomputed = await recomputeModelSurfaceCandidates(upload.model_file_id, {
          angle_tolerance_deg: restoredAngle,
          plane_tolerance_mm: restoredPlane,
        });
        assertRestoreIsCurrent(context);
        state.modelSurfaceCandidates = recomputed.surface_candidates ?? [];
      }
      const seed = payload.model.selectionSeed ?? null;
      const rotation = payload.model.rotation;
      if (seed && seed.version === 1) {
        try {
          const candidateListed =
            seed.mode === "candidate" &&
            typeof seed.candidateId === "string" &&
            state.modelSurfaceCandidates.some((item) => item.id === seed.candidateId);
          const selected = await selectModelSurface(upload.model_file_id, {
            face_index: seed.seedFaceIndex,
            ...(candidateListed && seed.candidateId
              ? { candidate_id: seed.candidateId }
              : {}),
            angle_tolerance_deg: seed.angleToleranceDeg,
            plane_tolerance_mm: seed.planeToleranceMm,
            // Older projects omitted the flag for connected-only selections.
            include_same_plane_disconnected: seed.includeSamePlaneDisconnected ?? false,
            model_transform: {
              rotation_deg: { x: rotation.x_deg, y: rotation.y_deg, z: rotation.z_deg },
            },
          });
          assertRestoreIsCurrent(context);
          if (restoredSelectionMatchesSeed(selected.selection, seed)) {
            state.modelSurfaceSelectionId = selected.selection_id;
            state.modelSurfaceSelection = selected.selection;
            state.modelSurfaceFootprint = selected.footprint;
          } else {
            state.modelSurfaceError = tRuntime("model_surface_restore_reselect_required");
          }
        } catch {
          assertRestoreIsCurrent(context);
          state.modelSurfaceError = tRuntime("model_surface_restore_reselect_required");
        }
      } else if (payload.model.faceIndex !== null) {
        state.modelSurfaceError = tRuntime("model_surface_restore_reselect_required");
      }
    }
    if (image && payload.editor.hadPreview) {
      let skipAutoPreviewForMissingForm = false;
      if (state.workshopForm) {
        await ensureWorkshopV3Bootstrapped();
        assertRestoreIsCurrent(context);
        const guard = evaluateWorkshopFormExportGuard(state.workshopForm);
        if (!guard.allowed) {
          // Keep the original workshopForm and project assets intact so the user can inspect
          // the missing-plugin warning or fork a flat copy, while export remains blocked.
          skipAutoPreviewForMissingForm = true;
        }
      }
      if (!skipAutoPreviewForMissingForm) {
        const source = buildConversionSourceParams(state);
        if (!source) throw new Error("Project color source is incomplete");
        const params = await buildPreviewParamsWithWorkshopForm(
          state,
          useSettingsStore.getState(),
          source,
          state.replacement_regions,
        );
        assertRestoreIsCurrent(context);
        submittedSmooth = params.enable_smooth_vector_preview;
        const preview = await convertPreview(image, params, undefined, { lut, materials, editor: editorFile });
        freshSessionId = preview.session_id;
        assertRestoreIsCurrent(context);
        state = { ...state, ...previewResultState(state, preview) };
        if (editorFile) {
          const receipt = await restoreEditorProject(preview.session_id, editorFile, newProjectIdentity());
          if (receipt.status !== "committed" || !receipt.result?.preview_url) throw new Error("Project editor restore was not confirmed");
          state = { ...state, ...editorCommitResultStateFromResponse(state, preview.session_id, receipt.operation, receipt.result), pendingEditorProject: null };
        } else if (state.free_color_set.size) {
          await mutateFreeColors(preview.session_id, "replace", Array.from(state.free_color_set));
        }
        if (document.schemaVersion === 1) state = await replayLegacyConverter(document, state, context);
        const selection = await getEditorSelection(preview.session_id);
        state = { ...state, ...selectionStateFromDocument(selection, state.previewBaseImageUrl ?? "") };
        if (wireMap) {
          const result = await uploadCloisonneWireMap(wireMap, preview.session_id);
          state.cloisonneWireMapThumbnailUrl = result.thumbnail_url;
          state.cloisonneWireMapSessionId = preview.session_id;
          state.cloisonneWireMapWarning = result.warnings.join(" ") || null;
          state.syncedWireMap = { sessionId: preview.session_id, file: wireMap,
            thumbnailUrl: result.thumbnail_url, warning: state.cloisonneWireMapWarning };
        }
        if (heightmap && state.enable_relief && state.autoHeightMode === "use-heightmap") {
          const result = await uploadHeightmap(heightmap, preview.session_id, state.heightmap_max_height);
          state.heightmapThumbnailUrl = result.thumbnail_url;
          state.heightmapUploadSessionId = preview.session_id;
          state.color_height_map = result.color_height_map;
        }
      }
    }
    assertRestoreIsCurrent(context);
    return { snapshot, document, state, freshSessionId, templateSessionId, submittedSmooth, rollbackState: previous };
  } catch (error) {
    if (freshSessionId) await closeSession(freshSessionId);
    if (templateSessionId) await closeSession(templateSessionId);
    throw error;
  }
}

export function createConverterProjectAdapter(): ProjectAdapter {
  return {
    kind: KIND, capture,
    unavailable: async (document) => ![1, SCHEMA].includes(document.schemaVersion),
    assertReadyToReplace: () => {
      const state = useConverterStore.getState();
      if (state.isLoading || state.isGenerating || state.batchLoading || state.isCropping || state.modelSurfaceLoading || state.modelSurfaceSelecting || editorMutationPending(state) || converterDocumentHistory.store.getState().busy) throw new Error("Wait for the converter operation before opening another project");
    },
    subscribe: (listener) => converterDocumentHistory.store.subscribe((next, previous) => {
      if (next.position !== previous.position) listener();
    }),
    reset: () => {
      const current = useConverterStore.getState();
      current.commitProjectRestore({ ...DEFAULT_STATE, lutList: current.lutList, lutListFull: current.lutListFull, nativeBrandGroups: current.nativeBrandGroups, bedSizes: current.bedSizes });
      converterDocumentHistory.reset();
    },
    validate: (document) => { payloadOf(document); },
    prepareRestore,
    commitRestore: (prepared, context) => {
      assertRestoreIsCurrent(context);
      const { state, snapshot, document } = prepared as PreparedConverter;
      const payload = payloadOf(document);
      const rotation = getSvgImageRotation(state.imageFile);
      const original = rotation && payload.imageRotations?.[payload.files.primary ?? ""]?.source === payload.files.original
        ? rotation.source : projectFile(snapshot, payload.files.original);
      if (state.imageFile && original) rememberDerivedImageSource(state.imageFile, original);
      state.imagePreviewUrl = state.imageFile ? URL.createObjectURL(state.imageFile) : null;
      state.modelSurfacePreviewUrl = state.modelSurfaceFile ? URL.createObjectURL(state.modelSurfaceFile) : null;
      converterDocumentHistory.replaceRuntime(() => useConverterStore.getState().commitProjectRestore(state));
    },
    rollbackRestore: async (prepared, context) => {
      assertRestoreIsCurrent(context);
      converterDocumentHistory.replaceRuntime(() => useConverterStore.getState().commitProjectRestore(prepared.rollbackState as ConverterState));
      const current = useConverterStore.getState();
      if (current.sessionId && !current.previewGlbUrl) current._pollAsyncGlb();
    },
    discardRestore: async (prepared) => {
      const { freshSessionId, templateSessionId, state } = prepared as PreparedConverter;
      if (freshSessionId) await closeSession(freshSessionId);
      if (templateSessionId) await closeSession(templateSessionId);
      for (const url of [state.imagePreviewUrl, state.modelSurfacePreviewUrl]) if (url?.startsWith("blob:")) URL.revokeObjectURL(url);
    },
    finalizeRestore: (prepared) => {
      converterDocumentHistory.reset();
      const previous = prepared.rollbackState as ConverterState;
      for (const url of [previous.imagePreviewUrl, previous.modelSurfacePreviewUrl]) if (url?.startsWith("blob:")) URL.revokeObjectURL(url);
      // Start derived work only after every workspace has committed. A failed
      // multi-workspace restore must never publish its temporary 3D result.
      const current = useConverterStore.getState();
      const { freshSessionId, submittedSmooth } = prepared as PreparedConverter;
      if (current.sessionId === freshSessionId && submittedSmooth !== null) {
        startPublishedPreviewGlb(current, submittedSmooth);
      }
    },
  };
}
