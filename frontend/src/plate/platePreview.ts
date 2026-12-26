import { create } from "zustand";
import { apiErrorToVisibleMessage } from "../api/client";
import {
  convertPreview,
  exportEditorProject,
  getEditorSelection,
  getGlbStatus,
  restoreEditorProject,
} from "../api/converter";
import { closeSession } from "../api/session";
import type { ColorReplacementItem, FridgeMagnetItem, PaletteEntry } from "../api/types";
import { buildFullRecipe, buildRecipeAssets } from "../recipe/exportRecipe";
import { restoreConverterRecipe } from "../recipe/importRecipe";
import { DEFAULT_STATE, useConverterStore } from "../stores/converter";
import { buildPreviewParams } from "../stores/converter/requests";
import { buildConversionSourceParams, extendOutlineThroughBacking } from "../stores/converter/sources";
import type { ConverterState } from "../stores/converter/types";
import { useSettingsStore, type NozzleSize } from "../stores/settingsStore";
import { colorRemapToReplacementRegions } from "../utils/colorUtils";
import { normalizeResourceUrl } from "../utils/resourceUrl";
import { joinConverterSettings } from "./converterSettings";
import { resolveEffectiveObjectParamsForObject } from "./effectiveObjectParams";
import type { ProjectAssets } from "./importFiles";
import { readEditorCheckpointTargetWidthMm } from "./plateExport";
import type { ObjectDocument, ObjectTransform, PlatePlan, ProjectDocument } from "./types";

export interface PlateObjectWorldPose {
  position: [number, number, number];
  rotationZ: number;
}

/**
 * Map centre-anchored plate coordinates (origin bottom-left, +Y up, +rot CCW)
 * to Three.js bed-centred coordinates (origin plate centre, +Y up, +rot CCW).
 */
export function computePlateObjectWorldPose(
  transform: Pick<ObjectTransform, "xMm" | "yMm" | "rotationDeg">,
  plate: Pick<PlatePlan, "widthMm" | "heightMm">,
): PlateObjectWorldPose {
  const plateW = Number.isFinite(plate.widthMm) && plate.widthMm > 0 ? plate.widthMm : 256;
  const plateH = Number.isFinite(plate.heightMm) && plate.heightMm > 0 ? plate.heightMm : 256;
  const x = Number.isFinite(transform.xMm) ? transform.xMm - plateW / 2 : 0;
  const y = Number.isFinite(transform.yMm) ? transform.yMm - plateH / 2 : 0;
  const rotDeg = Number.isFinite(transform.rotationDeg) ? transform.rotationDeg : 0;
  return {
    position: [x, y, 0],
    rotationZ: (rotDeg * Math.PI) / 180,
  };
}

/**
 * Deterministic preview signature for one project object.
 * Deliberately excludes xMm, yMm, and rotationDeg so 2D layout moves/rotations
 * never discard already-computed 2D/3D previews.
 */
export function computeObjectPreviewSignature(
  object: ObjectDocument,
  plate: PlatePlan,
): string {
  const cs = object.converterSettings;
  const effective = resolveEffectiveObjectParamsForObject(object, plate).values;
  const dimsAffectPreview = Boolean(
    cs?.features?.large_format?.large_format_enabled ||
    effective.svg_hole_compensation_enabled,
  );
  return JSON.stringify({
    workingImage: object.workingImage,
    editorCheckpointAssetId: object.editorCheckpointAssetId,
    outline: {
      enabled: effective.enable_outline,
      widthMm: effective.outline_width,
      throughBacking: object.outline.throughBacking === true,
      innerEnabled: object.outline.innerEnabled ?? effective.enable_outline,
      innerWidthMm: object.outline.innerWidthMm ?? effective.outline_width,
    },
    effectiveParams: effective,
    ...(dimsAffectPreview
      ? {
          widthMm: Number(object.transform.widthMm.toFixed(3)),
          heightMm: Number(object.transform.heightMm.toFixed(3)),
        }
      : {}),
    objectSettings: cs
      ? {
          base: cs.base,
          geometry: cs.geometry,
          features: cs.features,
          heightmapAssetId: cs.heightmapAssetId,
        }
      : null,
    plateSource: plate.converterSettings?.source ?? null,
    plateBase: plate.converterSettings?.base ?? null,
    plateGeometry: plate.converterSettings?.geometry ?? null,
    plateCoating: plate.converterSettings?.coating ?? null,
    materialSlots: plate.materialSlots.map((slot) => ({
      id: slot.id,
      directoryName: slot.directoryName ?? null,
      profileId: slot.profileId,
      profileVersion: slot.profileVersion,
    })),
    zBoundariesUm: plate.zBoundariesUm,
  });
}

export type PlateObjectGlbStatus = "idle" | "building" | "ready" | "error";

export interface PlateObjectPreviewEntry {
  projectId: string;
  projectEpoch: number;
  objectId: string;
  signature: string;
  status: "idle" | "previewing" | "ready" | "error";
  glbStatus: PlateObjectGlbStatus;
  sessionId: string | null;
  previewImageUrl: string | null;
  previewBaseImageUrl: string | null;
  originalPreviewUrl: string | null;
  previewGlbUrl: string | null;
  palette: PaletteEntry[];
  colorContours: Record<string, number[][][]>;
  previewWidthMm: number;
  previewHeightMm: number;
  previewPixelWidth: number | null;
  previewPixelHeight: number | null;
  spacerThick: number;
  colorLayerHeightMm: number;
  layerHeightMm: number;
  structureMode: string;
  enableOutline: boolean;
  outlineWidth: number;
  enableInnerOutline?: boolean;
  innerOutlineWidth?: number;
  outlineThroughBacking?: boolean;
  enableCoating: boolean;
  coatingHeightMm: number;
  enableRelief: boolean;
  enableCloisonne: boolean;
  wireWidthMm: number;
  wireHeightMm: number;
  addLoop: boolean;
  loopWidth: number;
  loopLength: number;
  loopHole: number;
  loopAngle: number;
  loopOffsetX: number;
  loopOffsetY: number;
  loopPositionPreset: string;
  enableFridgeMagnet: boolean;
  fridgeMagnets: FridgeMagnetItem[];
  colorRemapMap: Record<string, string>;
  colorHeightMap: Record<string, number>;
  lutMatchMode: ConverterState["lutMatchMode"];
  lutMatchInfo: ConverterState["lutMatchInfo"];
  error: string | null;
  updatedAt: number;
}

export interface PlatePreviewProgress {
  completed: number;
  total: number;
  currentObjectName: string | null;
}

interface PlatePreviewStoreState {
  projectId: string | null;
  projectEpoch: number;
  entries: Record<string, PlateObjectPreviewEntry>;
  isRunning: boolean;
  progress: PlatePreviewProgress | null;
  error: string | null;
  studioViewportView: "layout" | "preview";
  setStudioViewportView: (view: "layout" | "preview") => void;
  setProjectScope: (projectId: string, projectEpoch: number) => void;
  upsertEntry: (entry: PlateObjectPreviewEntry) => void;
  patchEntry: (objectId: string, patch: Partial<PlateObjectPreviewEntry>) => void;
  removeEntry: (objectId: string) => void;
  pruneToObjects: (projectId: string, projectEpoch: number, validObjectIds: ReadonlySet<string>) => void;
  setRunState: (patch: {
    isRunning?: boolean;
    progress?: PlatePreviewProgress | null;
    error?: string | null;
  }) => void;
  resetAll: () => void;
}

const releasedSessionListeners = new Set<(sessionId: string) => void>();
const PEER_GLB_POLL_INTERVAL_MS = 600;
const MAX_PEER_GLB_POLL_ATTEMPTS = 180;
const MAX_PEER_GLB_IDLE_ATTEMPTS = 6;
const EMPTY_STRING_RECORD: Record<string, string> = Object.freeze({});
const EMPTY_NUMBER_RECORD: Record<string, number> = Object.freeze({});
const peerGlbPollTokens = new Map<string, number>();
let peerGlbPollSequence = 0;

function cancelPeerGlbPoll(objectId: string): void {
  peerGlbPollTokens.delete(objectId);
}

function cancelAllPeerGlbPolls(): void {
  peerGlbPollTokens.clear();
}

/**
 * Background GLB status poller for any plate object whose 2D preview succeeded
 * and whose segmented/vector GLB is building asynchronously on the backend.
 * Upgrades the object's cached entry in-place to its true 3D GLB + contours
 * without waiting for the user to select that object.
 */
function startPeerGlbPolling(
  projectId: string,
  projectEpoch: number,
  objectId: string,
  sessionId: string,
  signature: string,
): void {
  const token = ++peerGlbPollSequence;
  peerGlbPollTokens.set(objectId, token);
  let attempts = 0;
  let idleAttempts = 0;

  const tick = async (): Promise<void> => {
    if (peerGlbPollTokens.get(objectId) !== token) return;
    attempts += 1;
    if (attempts > MAX_PEER_GLB_POLL_ATTEMPTS) {
      peerGlbPollTokens.delete(objectId);
      return;
    }
    const store = usePlatePreviewStore.getState();
    const current = store.entries[objectId];
    if (
      store.projectId !== projectId ||
      store.projectEpoch !== projectEpoch ||
      !current ||
      current.sessionId !== sessionId ||
      current.signature !== signature
    ) {
      if (peerGlbPollTokens.get(objectId) === token) {
        peerGlbPollTokens.delete(objectId);
      }
      return;
    }

    try {
      const status = await getGlbStatus(sessionId);
      if (peerGlbPollTokens.get(objectId) !== token) return;
      const latestStore = usePlatePreviewStore.getState();
      const latestEntry = latestStore.entries[objectId];
      if (
        latestStore.projectId !== projectId ||
        latestStore.projectEpoch !== projectEpoch ||
        !latestEntry ||
        latestEntry.sessionId !== sessionId ||
        latestEntry.signature !== signature
      ) {
        peerGlbPollTokens.delete(objectId);
        return;
      }

      if (status.status === "ready" && status.glb_url) {
        peerGlbPollTokens.delete(objectId);
        const normalized = normalizeResourceUrl(status.glb_url);
        if (normalized) {
          latestStore.patchEntry(objectId, {
            previewGlbUrl: normalized,
            glbStatus: "ready",
            ...(status.color_contours ? { colorContours: status.color_contours } : {}),
          });
          // If the user switched to this object while the background poll finished,
          // keep live converterStore synced immediately as well.
          const live = useConverterStore.getState();
          if (live.sessionId === sessionId && !live.previewGlbUrl) {
            useConverterStore.setState({
              previewGlbUrl: normalized,
              ...(status.color_contours ? { colorContours: status.color_contours } : {}),
            });
          }
        }
        return;
      }

      if (status.status === "error") {
        peerGlbPollTokens.delete(objectId);
        latestStore.patchEntry(objectId, { glbStatus: "error" });
        return;
      }

      if (status.status === "idle") {
        idleAttempts += 1;
        if (idleAttempts >= MAX_PEER_GLB_IDLE_ATTEMPTS) {
          peerGlbPollTokens.delete(objectId);
          latestStore.patchEntry(objectId, { glbStatus: "idle" });
          return;
        }
      } else {
        idleAttempts = 0;
      }

      window.setTimeout(() => {
        void tick();
      }, PEER_GLB_POLL_INTERVAL_MS);
    } catch {
      if (peerGlbPollTokens.get(objectId) === token) {
        peerGlbPollTokens.delete(objectId);
      }
    }
  };

  window.setTimeout(() => {
    void tick();
  }, PEER_GLB_POLL_INTERVAL_MS);
}

export function registerReleasedPlateSessionListener(
  listener: (sessionId: string) => void,
): () => void {
  releasedSessionListeners.add(listener);
  return () => {
    releasedSessionListeners.delete(listener);
  };
}

function notifyReleasedSession(sessionId: string | null | undefined, keepStillReferenced: () => boolean): void {
  if (!sessionId) return;
  if (keepStillReferenced()) return;
  if (useConverterStore.getState().sessionId === sessionId) return;
  for (const listener of releasedSessionListeners) {
    listener(sessionId);
  }
  void closeSession(sessionId).catch(() => {
    // Best-effort cleanup for superseded background preview sessions.
  });
}

function isSessionReferencedInEntries(
  entries: Record<string, PlateObjectPreviewEntry>,
  sessionId: string,
): boolean {
  for (const entry of Object.values(entries)) {
    if (entry.sessionId === sessionId) return true;
  }
  return false;
}

export const usePlatePreviewStore = create<PlatePreviewStoreState>((set, get) => ({
  projectId: null,
  projectEpoch: 0,
  entries: {},
  isRunning: false,
  progress: null,
  error: null,
  studioViewportView: "layout",

  setStudioViewportView: (view) => {
    if (get().studioViewportView !== view) {
      set({ studioViewportView: view });
    }
  },

  setProjectScope: (projectId, projectEpoch) => {
    const current = get();
    if (current.projectId === projectId && current.projectEpoch === projectEpoch) {
      return;
    }
    cancelAllPeerGlbPolls();
    const oldSessions = Array.from(
      new Set(
        Object.values(current.entries)
          .map((e) => e.sessionId)
          .filter((sid): sid is string => Boolean(sid)),
      ),
    );
    set({
      projectId,
      projectEpoch,
      entries: {},
      isRunning: false,
      progress: null,
      error: null,
    });
    for (const sid of oldSessions) {
      notifyReleasedSession(sid, () => isSessionReferencedInEntries(get().entries, sid));
    }
  },

  upsertEntry: (entry) => {
    const current = get();
    const prev = current.entries[entry.objectId];
    const supersededSession =
      prev?.sessionId && prev.sessionId !== entry.sessionId ? prev.sessionId : null;
    if (supersededSession) {
      cancelPeerGlbPoll(entry.objectId);
    }
    set({
      projectId: entry.projectId,
      projectEpoch: entry.projectEpoch,
      entries: {
        ...current.entries,
        [entry.objectId]: entry,
      },
    });
    if (supersededSession) {
      notifyReleasedSession(supersededSession, () =>
        isSessionReferencedInEntries(get().entries, supersededSession),
      );
    }
  },

  patchEntry: (objectId, patch) => {
    const current = get();
    const prev = current.entries[objectId];
    if (!prev) return;
    const next: PlateObjectPreviewEntry = {
      ...prev,
      ...patch,
      updatedAt: Date.now(),
    };
    const supersededSession =
      prev.sessionId && next.sessionId !== prev.sessionId ? prev.sessionId : null;
    if (supersededSession) {
      cancelPeerGlbPoll(objectId);
    }
    set({
      entries: {
        ...current.entries,
        [objectId]: next,
      },
    });
    if (supersededSession) {
      notifyReleasedSession(supersededSession, () =>
        isSessionReferencedInEntries(get().entries, supersededSession),
      );
    }
  },

  removeEntry: (objectId) => {
    const current = get();
    const prev = current.entries[objectId];
    if (!prev) return;
    cancelPeerGlbPoll(objectId);
    const nextEntries = { ...current.entries };
    delete nextEntries[objectId];
    set({ entries: nextEntries });
    if (prev.sessionId) {
      notifyReleasedSession(prev.sessionId, () =>
        isSessionReferencedInEntries(get().entries, prev.sessionId!),
      );
    }
  },

  pruneToObjects: (projectId, projectEpoch, validObjectIds) => {
    const current = get();
    if (current.projectId !== projectId || current.projectEpoch !== projectEpoch) {
      get().setProjectScope(projectId, projectEpoch);
      return;
    }
    const removedSessions: string[] = [];
    let changed = false;
    const nextEntries: Record<string, PlateObjectPreviewEntry> = {};
    for (const [id, entry] of Object.entries(current.entries)) {
      if (validObjectIds.has(id)) {
        nextEntries[id] = entry;
      } else {
        changed = true;
        cancelPeerGlbPoll(id);
        if (entry.sessionId) removedSessions.push(entry.sessionId);
      }
    }
    if (!changed) return;
    set({ entries: nextEntries });
    for (const sid of removedSessions) {
      notifyReleasedSession(sid, () => isSessionReferencedInEntries(get().entries, sid));
    }
  },

  setRunState: (patch) => set(patch),

  resetAll: () => {
    cancelAllPeerGlbPolls();
    const oldSessions = Array.from(
      new Set(
        Object.values(get().entries)
          .map((e) => e.sessionId)
          .filter((sid): sid is string => Boolean(sid)),
      ),
    );
    set({
      projectId: null,
      projectEpoch: 0,
      entries: {},
      isRunning: false,
      progress: null,
      error: null,
    });
    for (const sid of oldSessions) {
      notifyReleasedSession(sid, () => false);
    }
  },
}));

/** Check whether a session ID is currently owned by the multi-object plate preview cache. */
export function isSessionProtectedByPlatePreview(sessionId: string | null | undefined): boolean {
  if (!sessionId) return false;
  return isSessionReferencedInEntries(usePlatePreviewStore.getState().entries, sessionId);
}

/** Collect all file IDs that must remain alive for one preview entry. */
export function collectPlateEntryKeepUrls(entry: PlateObjectPreviewEntry): string[] {
  return [
    entry.previewImageUrl,
    entry.previewBaseImageUrl,
    entry.originalPreviewUrl,
    entry.previewGlbUrl,
  ].filter((url): url is string => Boolean(url));
}

function resolveEffectiveColorLayerHeightMm(state: Pick<
  ConverterState,
  "source_version" | "color_layers" | "layer_height_mm" | "materialLayerCount" | "materialLayerHeightMm" | "materialDynamicLayerCountEnabled" | "materialMaxLayerCount"
>): number {
  const isMaterial = state.source_version === "material";
  const layers = isMaterial
    ? (state.materialDynamicLayerCountEnabled ? state.materialMaxLayerCount : state.materialLayerCount)
    : (state.color_layers ?? 5);
  const layerH = isMaterial
    ? (state.materialLayerHeightMm > 0 ? state.materialLayerHeightMm : 0.08)
    : (state.layer_height_mm && state.layer_height_mm > 0 ? state.layer_height_mm : 0.08);
  const total = layers * layerH;
  return Number.isFinite(total) && total > 0 ? total : 0.4;
}

function resolveEffectiveLayerHeightMm(state: Pick<
  ConverterState,
  "source_version" | "layer_height_mm" | "materialLayerHeightMm"
>): number {
  if (state.source_version === "material") {
    return state.materialLayerHeightMm > 0 ? state.materialLayerHeightMm : 0.08;
  }
  return state.layer_height_mm && state.layer_height_mm > 0 ? state.layer_height_mm : 0.08;
}

/**
 * Snapshot the live `useConverterStore` preview state into `usePlatePreviewStore`
 * for the currently bound active object, including outline, keychain loop, magnets,
 * cloisonne, relief, and coating state so switching objects keeps full 3D fidelity.
 */
export function syncActiveObjectPreviewFromConverter(
  document: ProjectDocument,
  projectEpoch: number,
  activeObjectId: string | null,
  converterState: ConverterState = useConverterStore.getState(),
): PlateObjectPreviewEntry | null {
  if (!activeObjectId) return null;
  const object = document.objects.find((item) => item.id === activeObjectId);
  if (!object) return null;
  if (!converterState.sessionId || (!converterState.previewImageUrl && !converterState.previewBaseImageUrl)) {
    return null;
  }

  const signature = computeObjectPreviewSignature(object, document.plate);
  const existing = usePlatePreviewStore.getState().entries[object.id];
  const resolvedGlbUrl =
    converterState.previewGlbUrl ??
    (existing?.sessionId === converterState.sessionId ? existing.previewGlbUrl : null);

  const entry: PlateObjectPreviewEntry = {
    projectId: document.id,
    projectEpoch,
    objectId: object.id,
    signature,
    status: "ready",
    glbStatus: resolvedGlbUrl
      ? "ready"
      : existing?.sessionId === converterState.sessionId && existing.glbStatus === "error"
        ? "error"
        : "building",
    sessionId: converterState.sessionId,
    previewImageUrl: converterState.previewImageUrl,
    previewBaseImageUrl: converterState.previewBaseImageUrl,
    originalPreviewUrl: converterState.originalPreviewUrl,
    previewGlbUrl: resolvedGlbUrl,
    palette: converterState.palette,
    colorContours: converterState.colorContours,
    previewWidthMm: converterState.preview_width_mm ?? object.transform.widthMm,
    previewHeightMm: converterState.preview_height_mm ?? object.transform.heightMm,
    previewPixelWidth: converterState.previewPixelWidth,
    previewPixelHeight: converterState.previewPixelHeight,
    spacerThick: converterState.spacer_thick,
    colorLayerHeightMm: resolveEffectiveColorLayerHeightMm(converterState),
    layerHeightMm: resolveEffectiveLayerHeightMm(converterState),
    structureMode: converterState.structure_mode,
    enableOutline: converterState.enable_outline,
    outlineWidth: converterState.outline_width,
    enableInnerOutline: converterState.enable_inner_outline,
    innerOutlineWidth: converterState.inner_outline_width,
    outlineThroughBacking: extendOutlineThroughBacking(converterState),
    enableCoating: converterState.enable_coating,
    coatingHeightMm: converterState.coating_height_mm,
    enableRelief: converterState.enable_relief,
    enableCloisonne: converterState.enable_cloisonne,
    wireWidthMm: converterState.wire_width_mm,
    wireHeightMm: converterState.wire_height_mm,
    addLoop: converterState.add_loop,
    loopWidth: converterState.loop_width,
    loopLength: converterState.loop_length,
    loopHole: converterState.loop_hole,
    loopAngle: converterState.loop_angle,
    loopOffsetX: converterState.loop_offset_x,
    loopOffsetY: converterState.loop_offset_y,
    loopPositionPreset: converterState.loop_position_preset,
    enableFridgeMagnet: converterState.enable_fridge_magnet,
    fridgeMagnets: structuredClone(converterState.fridge_magnets),
    colorRemapMap:
      Object.keys(converterState.colorRemapMap).length === 0
        ? EMPTY_STRING_RECORD
        : { ...converterState.colorRemapMap },
    colorHeightMap:
      Object.keys(converterState.color_height_map).length === 0
        ? EMPTY_NUMBER_RECORD
        : { ...converterState.color_height_map },
    lutMatchMode: converterState.lutMatchMode,
    lutMatchInfo: converterState.lutMatchInfo ? { ...converterState.lutMatchInfo } : null,
    error: null,
    updatedAt: Date.now(),
  };

  usePlatePreviewStore.getState().upsertEntry(entry);

  // If the user switches away before the active object's async GLB finished,
  // keep polling in the background so it still upgrades to real 3D on the plate!
  if (!resolvedGlbUrl && entry.glbStatus === "building" && entry.sessionId) {
    startPeerGlbPolling(document.id, projectEpoch, object.id, entry.sessionId, signature);
  }
  return entry;
}

/**
 * If a valid cached preview exists for `object` (matching content signature),
 * hydrate it directly into `useConverterStore` without triggering `useAutoPreview`.
 */
export function restoreCachedPreviewToConverter(
  document: ProjectDocument,
  projectEpoch: number,
  objectId: string,
): boolean {
  const store = usePlatePreviewStore.getState();
  if (store.projectId !== document.id || store.projectEpoch !== projectEpoch) {
    return false;
  }
  const object = document.objects.find((item) => item.id === objectId);
  if (!object) return false;
  // The standard editor restore hydrates the committed revisions and selection.
  // The plate cache only holds display artifacts.
  if (object.editorCheckpointAssetId) return false;
  const entry = store.entries[objectId];
  if (!entry || entry.status !== "ready" || !entry.sessionId || !entry.previewImageUrl) {
    return false;
  }
  const expectedSignature = computeObjectPreviewSignature(object, document.plate);
  if (entry.signature !== expectedSignature) {
    return false;
  }

  const currentConverter = useConverterStore.getState();
  useConverterStore.setState({
    sessionId: entry.sessionId,
    previewImageUrl: entry.previewImageUrl,
    previewBaseImageUrl: entry.previewBaseImageUrl ?? entry.previewImageUrl,
    originalPreviewUrl: entry.originalPreviewUrl ?? entry.previewImageUrl,
    previewGlbUrl: entry.previewGlbUrl,
    modelUrl: null,
    palette: entry.palette,
    colorContours: entry.colorContours,
    preview_width_mm: entry.previewWidthMm,
    preview_height_mm: entry.previewHeightMm,
    previewPixelWidth: entry.previewPixelWidth,
    previewPixelHeight: entry.previewPixelHeight,
    lutMatchMode: entry.lutMatchMode,
    lutMatchInfo: entry.lutMatchInfo,
    hasManualPreview: true,
    previewAutoRefreshPending: false,
    previewSubmissionSequence: currentConverter.previewSubmissionSequence + 1,
    error: null,
  });

  if (!entry.previewGlbUrl) {
    useConverterStore.getState()._pollAsyncGlb();
  }
  return true;
}

let activePlatePreviewRunId = 0;
let activePlatePreviewAbort: AbortController | null = null;

export function cancelActivePlatePreviewRun(): void {
  activePlatePreviewRunId += 1;
  if (activePlatePreviewAbort) {
    activePlatePreviewAbort.abort();
    activePlatePreviewAbort = null;
  }
  const state = usePlatePreviewStore.getState();
  if (state.isRunning) {
    state.setRunState({ isRunning: false, progress: null });
  }
}

function normalizePreviewPalette(palette: PaletteEntry[] | undefined): PaletteEntry[] {
  return (palette ?? []).map((entry) => ({
    ...entry,
    quantized_hex: entry.quantized_hex.replace(/^#/, ""),
    matched_hex: entry.matched_hex.replace(/^#/, ""),
  }));
}

async function prepareIsolatedPlatePreview(document: ProjectDocument, object: ObjectDocument, assets: ProjectAssets) {
  const plate = document.plate;
  const workingFile = assets.get(object.workingImage.assetId);
  const heightmapFile = object.converterSettings?.heightmapAssetId
    ? assets.get(object.converterSettings.heightmapAssetId)
    : null;
  const editorFile = object.editorCheckpointAssetId
    ? assets.get(object.editorCheckpointAssetId)
    : null;
  const recipe = joinConverterSettings(object, plate);
  const liveSettings = useSettingsStore.getState();
  const liveConverter = useConverterStore.getState();

  const requestSettings = {
    ...liveSettings,
    printerModel: recipe.device.printer_id || liveSettings.printerModel,
    slicerSoftware: recipe.device.slicer || liveSettings.slicerSoftware,
    nozzleSize: (recipe.device.nozzle_size as NozzleSize) || liveSettings.nozzleSize,
    deviceProfileId: recipe.device.device_profile_id ?? liveSettings.deviceProfileId,
    buildPlateId: recipe.device.build_plate_id ?? liveSettings.buildPlateId,
    custom3mfTemplateId: recipe.device.custom_3mf_template_id ?? liveSettings.custom3mfTemplateId,
    svgPixelsPerMm:
      typeof recipe.base.svg_pixels_per_mm === "number"
        ? recipe.base.svg_pixels_per_mm
        : liveSettings.svgPixelsPerMm,
    materialDeltaE00Tolerance:
      typeof recipe.source?.material_delta_e00_tolerance === "number"
        ? recipe.source.material_delta_e00_tolerance
        : liveSettings.materialDeltaE00Tolerance,
  };

  const recipeAssets = await buildRecipeAssets(workingFile, heightmapFile, editorFile);
  const fullRecipe = await buildFullRecipe(
    recipe,
    { width: 1, height: 1, mime_type: "image/png" },
    recipeAssets,
    object.converterSettings?.workshopSource ?? null,
  );
  const restored = restoreConverterRecipe(fullRecipe, [...liveConverter.lutListFull]);

  const objectState: ConverterState = {
    ...DEFAULT_STATE,
    ...restored.state,
    lutListFull: [...liveConverter.lutListFull],
    legacyCatalogGroups: [...liveConverter.legacyCatalogGroups],
    nativeBrandGroups: [...liveConverter.nativeBrandGroups],
    bedSizes: [...liveConverter.bedSizes],
    imageFile: restored.assetFile,
    heightmapFile: restored.heightmapFile,
    target_width_mm: object.transform.widthMm,
    target_height_mm: object.transform.heightMm,
  };

  const sourceParams = buildConversionSourceParams(objectState, requestSettings);
  if (!sourceParams) {
    throw new Error(`Object "${object.name}" does not have a valid color source configured`);
  }

  const remapRegions = colorRemapToReplacementRegions(objectState.colorRemapMap, objectState.palette);
  const previewReplacements: ColorReplacementItem[] = editorFile
    ? []
    : [...objectState.replacement_regions, ...remapRegions];
  const checkpointWidthMm = await readEditorCheckpointTargetWidthMm(editorFile);
  const previewWidthMm = checkpointWidthMm ?? object.transform.widthMm;
  const previewParams = buildPreviewParams(
    { ...objectState, target_width_mm: previewWidthMm },
    requestSettings,
    sourceParams,
    previewReplacements,
  );
  return { editorFile, restored, objectState, checkpointWidthMm, previewWidthMm, previewParams };
}

/** Build an edited checkpoint without changing the live object or its session. */
export async function rematchImageEditorCheckpoint(
  document: ProjectDocument,
  object: ObjectDocument,
  assets: ProjectAssets,
  _sourceAssetId: string,
): Promise<{ checkpointFile: File; selectionRetained: boolean; retainedRecipeOverrides: number }> {
  const { editorFile, restored, previewParams } = await prepareIsolatedPlatePreview(document, object, assets);
  if (!editorFile) throw new Error("Missing source editor checkpoint");
  const fresh = await convertPreview(restored.assetFile, previewParams);
  try {
    const receipt = await restoreEditorProject(
      fresh.session_id,
      editorFile,
      `project-rematch-${crypto.randomUUID()}`,
    );
    if (receipt.status !== "committed" || receipt.selection_revision == null || !receipt.result?.preview_url) {
      throw new Error("The edited preview did not confirm its selection and constraints");
    }
    const selection = await getEditorSelection(fresh.session_id);
    if (selection.selection_revision !== receipt.selection_revision ||
        selection.editor_content_revision !== receipt.editor_content_revision) {
      throw new Error("The edited preview changed before its checkpoint was saved");
    }
    const checkpointFile = await exportEditorProject(
      fresh.session_id, receipt.editor_content_revision, receipt.selection_revision,
    );
    return {
      checkpointFile,
      selectionRetained: selection.selected_pixel_count > 0,
      retainedRecipeOverrides: receipt.result.recipe_overrides?.length ?? 0,
    };
  } finally {
    await closeSession(fresh.session_id).catch(() => {});
  }
}

async function previewIsolatedPlateObject(params: {
  document: ProjectDocument;
  projectEpoch: number;
  object: ObjectDocument;
  assets: ProjectAssets;
  signal: AbortSignal;
}): Promise<PlateObjectPreviewEntry> {
  const { document, projectEpoch, object, assets, signal } = params;
  const signature = computeObjectPreviewSignature(object, document.plate);
  const { editorFile, restored, objectState, checkpointWidthMm, previewWidthMm, previewParams } =
    await prepareIsolatedPlatePreview(document, object, assets);

  const response = await convertPreview(restored.assetFile, previewParams, signal);
  const sessionId = response.session_id;
  if (signal.aborted) {
    void closeSession(sessionId).catch(() => {});
    throw new DOMException("Aborted", "AbortError");
  }

  let previewImageUrl = normalizeResourceUrl(response.preview_url) ?? response.preview_url;
  const sourcePreviewUrl = previewImageUrl;
  let previewBaseImageUrl =
    normalizeResourceUrl(response.dimensions?.preview_raw_url) ?? sourcePreviewUrl;
  let previewGlbUrl = response.preview_glb_url
    ? normalizeResourceUrl(response.preview_glb_url)
    : null;
  const palette = normalizePreviewPalette(response.palette);

  if (editorFile) {
    try {
      const restoredCommit = await restoreEditorProject(
        sessionId,
        editorFile,
        `plate-preview-${crypto.randomUUID()}`,
      );
      if (signal.aborted) throw new DOMException("Aborted", "AbortError");
      if (restoredCommit.status !== "committed" || !restoredCommit.result?.preview_url) {
        throw new Error(`Failed to restore confirmed edits for object "${object.name}"`);
      }
      previewImageUrl =
        normalizeResourceUrl(restoredCommit.result.preview_url) ?? restoredCommit.result.preview_url;
      previewBaseImageUrl = previewImageUrl;
      previewGlbUrl = normalizeResourceUrl(restoredCommit.result.preview_glb_url) ?? null;
    } catch (err) {
      void closeSession(sessionId).catch(() => {});
      throw err;
    }
  }

  return {
    projectId: document.id,
    projectEpoch,
    objectId: object.id,
    signature,
    status: "ready",
    glbStatus: previewGlbUrl ? "ready" : "building",
    sessionId,
    previewImageUrl,
    previewBaseImageUrl,
    originalPreviewUrl: sourcePreviewUrl,
    previewGlbUrl,
    palette,
    colorContours: response.contours ?? {},
    previewWidthMm,
    previewHeightMm: checkpointWidthMm !== null && response.dimensions?.width > 0
      ? previewWidthMm * response.dimensions.height / response.dimensions.width
      : object.transform.heightMm,
    previewPixelWidth: response.dimensions?.width ?? null,
    previewPixelHeight: response.dimensions?.height ?? null,
    spacerThick: objectState.spacer_thick,
    colorLayerHeightMm: resolveEffectiveColorLayerHeightMm(objectState),
    layerHeightMm: resolveEffectiveLayerHeightMm(objectState),
    structureMode: objectState.structure_mode,
    enableOutline: objectState.enable_outline,
    outlineWidth: objectState.outline_width,
    enableInnerOutline: objectState.enable_inner_outline,
    innerOutlineWidth: objectState.inner_outline_width,
    outlineThroughBacking: extendOutlineThroughBacking(objectState),
    enableCoating: objectState.enable_coating,
    coatingHeightMm: objectState.coating_height_mm,
    enableRelief: objectState.enable_relief,
    enableCloisonne: objectState.enable_cloisonne,
    wireWidthMm: objectState.wire_width_mm,
    wireHeightMm: objectState.wire_height_mm,
    addLoop: objectState.add_loop,
    loopWidth: objectState.loop_width,
    loopLength: objectState.loop_length,
    loopHole: objectState.loop_hole,
    loopAngle: objectState.loop_angle,
    loopOffsetX: objectState.loop_offset_x,
    loopOffsetY: objectState.loop_offset_y,
    loopPositionPreset: objectState.loop_position_preset,
    enableFridgeMagnet: objectState.enable_fridge_magnet,
    fridgeMagnets: structuredClone(objectState.fridge_magnets),
    colorRemapMap:
      Object.keys(objectState.colorRemapMap).length === 0
        ? EMPTY_STRING_RECORD
        : { ...objectState.colorRemapMap },
    colorHeightMap:
      Object.keys(objectState.color_height_map).length === 0
        ? EMPTY_NUMBER_RECORD
        : { ...objectState.color_height_map },
    lutMatchMode: response.lut_match_mode ?? "legacy",
    lutMatchInfo: response.lut_match_info ?? { match_mode: response.lut_match_mode ?? "legacy" },
    error: null,
    updatedAt: Date.now(),
  };
}

export interface RunPlatePreviewOptions {
  getDocument: () => ProjectDocument;
  getProjectEpoch: () => number;
  getActiveObjectId: () => string | null;
  assets: ProjectAssets;
  flushActive?: () => Promise<void>;
  /** Force re-running active object preview even if signature matches (default true on manual button click). */
  forceActive?: boolean;
  /** Force re-running peer objects too (default false — reuses valid cached peer previews). */
  forcePeers?: boolean;
  /** Switch viewport to 3D preview when starting. */
  switchTo3D?: boolean;
}

/**
 * Preview all placed objects on the virtual build plate cleanly and concurrently:
 * - Active object uses `useConverterStore.submitPreview()` so its 2D editor, palette,
 *   layer masks, and full interactive 3D GLB stay wired to the inspector.
 * - Peer placed objects run in isolated sessions with bounded concurrency (2) without
 *   touching global `useConverterStore`, immediately display their matched 2D slab,
 *   and automatically poll `/glb-status/{sid}` in the background so EVERY object on
 *   the virtual build plate upgrades to its real 3D GLB + outline + loop + magnets.
 */
export async function runWholePlatePreview(options: RunPlatePreviewOptions): Promise<void> {
  const {
    getDocument,
    getProjectEpoch,
    getActiveObjectId,
    assets,
    flushActive,
    forceActive = true,
    forcePeers = false,
    switchTo3D = true,
  } = options;

  if (switchTo3D) {
    usePlatePreviewStore.getState().setStudioViewportView("preview");
  }

  const initialDoc = getDocument();
  const initialEpoch = getProjectEpoch();
  const placedObjects = initialDoc.objects.filter((obj) => obj.placement === "plate");

  // Legacy single-image mode (no project objects adopted yet): delegate directly.
  if (placedObjects.length === 0) {
    await useConverterStore.getState().submitPreview();
    return;
  }

  cancelActivePlatePreviewRun();
  const runId = ++activePlatePreviewRunId;
  const abortController = new AbortController();
  activePlatePreviewAbort = abortController;
  const { signal } = abortController;

  const isRunCurrent = (): boolean =>
    runId === activePlatePreviewRunId &&
    !signal.aborted &&
    getDocument().id === initialDoc.id &&
    getProjectEpoch() === initialEpoch;

  usePlatePreviewStore.getState().setProjectScope(initialDoc.id, initialEpoch);

  if (flushActive) {
    try {
      await flushActive();
    } catch {
      // Proceed with latest committed document state if flush is skipped/busy.
    }
    if (!isRunCurrent()) return;
  }

  const doc = getDocument();
  const epoch = getProjectEpoch();
  const activeId = getActiveObjectId();
  const placed = doc.objects.filter((obj) => obj.placement === "plate");
  const activeOnPlate = activeId ? placed.find((obj) => obj.id === activeId) ?? null : null;
  const peers = placed.filter((obj) => obj.id !== activeOnPlate?.id);

  // Determine which peer objects need a fresh preview (or need their GLB polled if still missing).
  const currentEntries = usePlatePreviewStore.getState().entries;
  const stalePeers: ObjectDocument[] = [];
  for (const peer of peers) {
    const expectedSig = computeObjectPreviewSignature(peer, doc.plate);
    const entry = currentEntries[peer.id];
    const isFresh = Boolean(
      !forcePeers &&
        entry &&
        entry.status === "ready" &&
        entry.sessionId &&
        entry.previewImageUrl &&
        entry.signature === expectedSig,
    );
    if (!isFresh) {
      stalePeers.push(peer);
    } else if (entry && !entry.previewGlbUrl && entry.sessionId && entry.glbStatus !== "error") {
      // Fresh 2D preview whose GLB hasn't been picked up yet: ensure background GLB poll is active.
      usePlatePreviewStore.getState().patchEntry(peer.id, { glbStatus: "building" });
      startPeerGlbPolling(doc.id, epoch, peer.id, entry.sessionId, expectedSig);
    }
  }

  const activeNeedsRun = Boolean(
    activeOnPlate &&
      (forceActive ||
        (() => {
          const entry = currentEntries[activeOnPlate.id];
          const live = useConverterStore.getState();
          return (
            !entry ||
            entry.status !== "ready" ||
            entry.signature !== computeObjectPreviewSignature(activeOnPlate, doc.plate) ||
            !live.sessionId
          );
        })()),
  );

  const totalToRun = (activeNeedsRun ? 1 : 0) + stalePeers.length;
  if (totalToRun === 0) {
    if (activeOnPlate) {
      syncActiveObjectPreviewFromConverter(doc, epoch, activeOnPlate.id);
    }
    usePlatePreviewStore.getState().setRunState({
      isRunning: false,
      progress: null,
      error: null,
    });
    return;
  }

  let completed = 0;
  usePlatePreviewStore.getState().setRunState({
    isRunning: true,
    error: null,
    progress: {
      completed: 0,
      total: totalToRun,
      currentObjectName: activeOnPlate?.name ?? stalePeers[0]?.name ?? null,
    },
  });

  const markProgress = (nextName: string | null) => {
    if (!isRunCurrent()) return;
    completed += 1;
    usePlatePreviewStore.getState().setRunState({
      progress: {
        completed: Math.min(completed, totalToRun),
        total: totalToRun,
        currentObjectName: nextName,
      },
    });
  };

  // Mark pending peer objects as previewing so the 3D scene can show subtle progress.
  for (const peer of stalePeers) {
    const prev = usePlatePreviewStore.getState().entries[peer.id];
    const geom = peer.converterSettings?.geometry;
    const features = peer.converterSettings?.features;
    usePlatePreviewStore.getState().upsertEntry({
      ...(prev ?? {
        projectId: doc.id,
        projectEpoch: epoch,
        objectId: peer.id,
        signature: computeObjectPreviewSignature(peer, doc.plate),
        glbStatus: "idle" as const,
        sessionId: null,
        previewImageUrl: null,
        previewBaseImageUrl: null,
        originalPreviewUrl: null,
        previewGlbUrl: null,
        palette: [],
        colorContours: {},
        previewWidthMm: peer.transform.widthMm,
        previewHeightMm: peer.transform.heightMm,
        previewPixelWidth: null,
        previewPixelHeight: null,
        spacerThick: doc.plate.converterSettings?.geometry?.spacer_thick ?? 1.2,
        colorLayerHeightMm: 0.4,
        layerHeightMm: 0.08,
        structureMode: doc.plate.converterSettings?.geometry?.structure_mode ?? "Double-sided",
        enableOutline: peer.outline.enabled,
        outlineWidth: peer.outline.widthMm,
        enableInnerOutline: peer.outline.innerEnabled ?? peer.outline.enabled,
        innerOutlineWidth: peer.outline.innerWidthMm ?? peer.outline.widthMm,
        outlineThroughBacking: peer.outline.throughBacking === true,
        enableCoating: Boolean(doc.plate.converterSettings?.coating?.enable_coating),
        coatingHeightMm: doc.plate.converterSettings?.coating?.coating_height_mm ?? 0.08,
        enableRelief: Boolean(features?.relief?.enable_relief),
        enableCloisonne: Boolean(features?.cloisonne?.enable_cloisonne),
        wireWidthMm: features?.cloisonne?.wire_width_mm ?? 0.4,
        wireHeightMm: features?.cloisonne?.wire_height_mm ?? 0.1,
        addLoop: Boolean(geom?.add_loop),
        loopWidth: geom?.loop_width ?? 4,
        loopLength: geom?.loop_length ?? 8,
        loopHole: geom?.loop_hole ?? 2.5,
        loopAngle: geom?.loop_angle ?? 0,
        loopOffsetX: geom?.loop_offset_x ?? 0,
        loopOffsetY: geom?.loop_offset_y ?? 0,
        loopPositionPreset: geom?.loop_position_preset ?? "top-center",
        enableFridgeMagnet: Boolean(features?.fridge_magnet?.enable_fridge_magnet),
        fridgeMagnets: structuredClone(features?.fridge_magnet?.fridge_magnets ?? []),
        colorRemapMap: {},
        colorHeightMap: {},
        resolvedMaterialVersions: null,
        lutMatchMode: "legacy",
        lutMatchInfo: null,
        error: null,
        updatedAt: Date.now(),
      }),
      projectId: doc.id,
      projectEpoch: epoch,
      signature: computeObjectPreviewSignature(peer, doc.plate),
      status: "previewing",
      error: null,
      updatedAt: Date.now(),
    });
  }

  let firstError: string | null = null;

  // 1) Active object preview (through canonical converter store)
  const activePromise = activeNeedsRun && activeOnPlate
    ? (async () => {
        try {
          await useConverterStore.getState().submitPreview();
          if (!isRunCurrent()) return;
          const live = useConverterStore.getState();
          if (live.error) {
            firstError ??= live.error;
            usePlatePreviewStore.getState().patchEntry(activeOnPlate.id, {
              status: "error",
              error: live.error,
            });
          } else {
            syncActiveObjectPreviewFromConverter(getDocument(), getProjectEpoch(), activeOnPlate.id, live);
          }
        } catch (err) {
          if (!isRunCurrent()) return;
          const msg = apiErrorToVisibleMessage(err, "Preview failed");
          firstError ??= msg;
          usePlatePreviewStore.getState().patchEntry(activeOnPlate.id, {
            status: "error",
            error: msg,
          });
        } finally {
          markProgress(stalePeers[0]?.name ?? null);
        }
      })()
    : Promise.resolve();

  // 2) Peer objects with bounded concurrency = 2, immediately kicking off async GLB poll
  const peerQueue = [...stalePeers];
  const runPeerWorker = async () => {
    while (peerQueue.length > 0 && isRunCurrent()) {
      const peer = peerQueue.shift();
      if (!peer) break;
      try {
        const entry = await previewIsolatedPlateObject({
          document: doc,
          projectEpoch: epoch,
          object: peer,
          assets,
          signal,
        });
        if (!isRunCurrent()) {
          if (entry.sessionId) {
            void closeSession(entry.sessionId).catch(() => {});
          }
          return;
        }
        // Verify object still exists on plate before publishing.
        const latestDoc = getDocument();
        if (!latestDoc.objects.some((item) => item.id === peer.id)) {
          if (entry.sessionId) {
            void closeSession(entry.sessionId).catch(() => {});
          }
          continue;
        }
        usePlatePreviewStore.getState().upsertEntry(entry);
        // Immediately poll /glb-status in the background so this peer object upgrades
        // to its full real 3D GLB + outline + keychain loop + magnets without selection!
        if (!entry.previewGlbUrl && entry.sessionId) {
          startPeerGlbPolling(doc.id, epoch, peer.id, entry.sessionId, entry.signature);
        }
      } catch (err) {
        if (!isRunCurrent()) return;
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (err instanceof Error && err.name === "CanceledError") return;
        const msg = apiErrorToVisibleMessage(err, "Preview failed");
        firstError ??= `${peer.name}: ${msg}`;
        usePlatePreviewStore.getState().patchEntry(peer.id, {
          status: "error",
          glbStatus: "error",
          error: msg,
        });
      } finally {
        markProgress(peerQueue[0]?.name ?? null);
      }
    }
  };

  await Promise.all([
    activePromise,
    runPeerWorker(),
    stalePeers.length > 1 ? runPeerWorker() : Promise.resolve(),
  ]);

  if (isRunCurrent()) {
    activePlatePreviewAbort = null;
    usePlatePreviewStore.getState().setRunState({
      isRunning: false,
      progress: null,
      error: firstError,
    });
  }
}
