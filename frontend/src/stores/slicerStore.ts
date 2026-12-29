import { create } from "zustand";
import type { LibraryDeliverySummary, SlicerInfo } from "../api/types";
import { apiErrorToVisibleMessage } from "../api/client";
import {
  detectSlicers as apiDetectSlicers,
  launchSlicer as apiLaunchSlicer,
  validateCustomSlicerPath as apiValidateCustomSlicerPath,
} from "../api/slicer";
import { useProjectSessionStore } from "./projectSessionStore";
import { readConverterArtifactSource } from "./generatedArtifactInvalidation";
import { useSettingsStore } from "./settingsStore";
import { useProjectUi } from "../project/controller";
import {
  getDetectedSlicerIdForSoftware,
  getSoftwareIdForDetectedSlicerId,
} from "../utils/settingsOptionIds";

function isApiFilesUrl(value: string): boolean {
  return value.trim().startsWith("/api/files/");
}

// ========== State Interface ==========

export interface ArtifactSourceProvenance {
  title?: string;
  mode?: string;
  workId?: string;
  taskId?: string;
  projectId?: string;
  revisionId?: string;
  baseRevisionId?: string;
  dirtyDraft?: boolean;
}

export interface SlicerLaunchContext extends ArtifactSourceProvenance {
  opId?: string;
  summary?: Record<string, unknown>;
}

const MAX_FROZEN_ARTIFACTS = 64;

function captureCurrentArtifactProvenance(
  overrides?: Partial<ArtifactSourceProvenance>,
): ArtifactSourceProvenance {
  const projectSession = useProjectSessionStore.getState();
  const projectUi = useProjectUi.getState();
  const projectTitle = projectSession.snapshot?.manifest?.name?.trim() || projectUi.name?.trim();
  const resolvedTitle =
    overrides?.title?.trim() ||
    (projectTitle && projectTitle !== "Untitled" ? projectTitle : undefined);
  const resolvedWorkId = overrides?.workId || projectUi.activeWorkId || undefined;
  const projectId = overrides?.projectId ?? (projectSession.activeProjectId ?? undefined);
  const dirtyDraft =
    overrides?.dirtyDraft !== undefined
      ? overrides.dirtyDraft
      : projectId
        ? Boolean(projectSession.dirty)
        : undefined;
  const revisionId =
    overrides?.revisionId !== undefined
      ? overrides.revisionId
      : projectId && !dirtyDraft
        ? (projectSession.savedRevisionId ?? projectSession.snapshot?.project?.revisionId ?? undefined)
        : undefined;
  const baseRevisionId =
    overrides?.baseRevisionId !== undefined
      ? overrides.baseRevisionId
      : projectId && dirtyDraft
        ? (projectSession.savedRevisionId ?? projectSession.snapshot?.project?.revisionId ?? undefined)
        : undefined;

  return {
    ...(resolvedTitle ? { title: resolvedTitle } : {}),
    ...(overrides?.mode ? { mode: overrides.mode } : {}),
    ...(resolvedWorkId ? { workId: resolvedWorkId } : {}),
    ...(overrides?.taskId ? { taskId: overrides.taskId } : {}),
    ...(projectId ? { projectId } : {}),
    ...(revisionId ? { revisionId } : {}),
    ...(baseRevisionId ? { baseRevisionId } : {}),
    ...(dirtyDraft !== undefined ? { dirtyDraft } : {}),
  };
}

export interface SlicerState {
  slicers: SlicerInfo[];
  selectedSlicerId: string | null;
  isDetecting: boolean;
  isLaunching: boolean;
  isValidatingCustomPath: boolean;
  launchMessage: string | null;
  lastLibraryDelivery: LibraryDeliverySummary | null;
  artifactProvenanceBySource: Record<string, ArtifactSourceProvenance>;
  customPathMessage: string | null;
  customPathError: string | null;
  error: string | null;
}

// ========== Actions Interface ==========

export interface SlicerActions {
  detectSlicers: () => Promise<void>;
  setSelectedSlicerId: (id: string | null) => void;
  selectLaunchSlicerId: (id: string | null) => void;
  validateAndSaveCustomSlicerPath: (path: string) => Promise<void>;
  clearCustomSlicerPath: () => void;
  freezeArtifactProvenance: (
    artifactSource: string,
    overrides?: Partial<ArtifactSourceProvenance>,
  ) => ArtifactSourceProvenance;
  launchSlicer: (
    artifactSource: string,
    slicerId?: string | null,
    context?: SlicerLaunchContext,
  ) => Promise<void>;
  clearMessage: () => void;
}

// ========== Default State ==========

const DEFAULT_STATE: SlicerState = {
  slicers: [],
  selectedSlicerId: null,
  isDetecting: false,
  isLaunching: false,
  isValidatingCustomPath: false,
  launchMessage: null,
  lastLibraryDelivery: null,
  artifactProvenanceBySource: {},
  customPathMessage: null,
  customPathError: null,
  error: null,
};

function hasApiResponse(error: unknown): boolean {
  return (
    typeof error === "object" &&
    error !== null &&
    "response" in error
  );
}

function slicerErrorToVisibleMessage(
  error: unknown,
  fallback: string,
): string {
  if (error instanceof Error || hasApiResponse(error)) {
    return apiErrorToVisibleMessage(error, fallback);
  }
  return fallback;
}

export const FALLBACK_SLICER_PRIORITY: readonly string[] = [
  "orca_slicer",
  "snapmaker_orca",
  "flash_studio",
  "anycubic_slicer_next",
  "elegoo_slicer",
  "qidi_studio",
  "prusa_slicer",
  "cura",
];

export function pickFallbackInstalledSlicer(
  slicers: SlicerInfo[],
  preferredSlicerId: string | null,
): SlicerInfo | null {
  if (preferredSlicerId) {
    const matched = slicers.find((slicer) => slicer.id === preferredSlicerId);
    if (matched) {
      return matched;
    }
  }
  for (const candidateId of FALLBACK_SLICER_PRIORITY) {
    const matched = slicers.find((slicer) => slicer.id === candidateId);
    if (matched) {
      return matched;
    }
  }
  return slicers[0] ?? null;
}

export function resolveSelectedSlicerId(
  slicers: SlicerInfo[],
  lastSlicerId: string | null,
  slicerSoftware: string,
): string | null {
  const preferredConfiguredId = getDetectedSlicerIdForSoftware(slicerSoftware);
  const configuredMatch = preferredConfiguredId
    ? slicers.find((slicer) => slicer.id === preferredConfiguredId)
    : null;
  if (configuredMatch) {
    return configuredMatch.id;
  }
  if (preferredConfiguredId === "bambu_studio") {
    return pickFallbackInstalledSlicer(slicers, lastSlicerId)?.id ?? null;
  }
  if (preferredConfiguredId) {
    return null;
  }

  const restored = slicers.find((slicer) => slicer.id === lastSlicerId);
  return restored ? restored.id : (slicers[0]?.id ?? null);
}

async function waitForPersistedSettingsHydration(): Promise<void> {
  const persistApi = useSettingsStore.persist;
  if (typeof persistApi?.hasHydrated !== "function" || persistApi.hasHydrated()) {
    return;
  }
  await new Promise<void>((resolve) => {
    const unsub = persistApi.onFinishHydration(() => {
      unsub();
      resolve();
    });
    if (persistApi.hasHydrated()) {
      unsub();
      resolve();
    }
  });
}

export function mergeCustomSlicer(
  slicers: SlicerInfo[],
  customSlicer: SlicerInfo | null,
): SlicerInfo[] {
  if (!customSlicer) {
    return slicers;
  }
  const customPath = customSlicer.exe_path?.trim() ?? "";
  const rest = slicers.filter(
    (slicer) => {
      if (slicer.id === customSlicer.id) {
        return false;
      }
      const slicerPath = slicer.exe_path?.trim() ?? "";
      return !(customPath && slicerPath && slicerPath === customPath);
    },
  );
  return [{ ...customSlicer, source: customSlicer.source ?? "custom" }, ...rest];
}

// ========== Store ==========

export const useSlicerStore = create<SlicerState & SlicerActions>(
  (set, _get) => ({
    ...DEFAULT_STATE,

    detectSlicers: async () => {
      set({ isDetecting: true, error: null });
      try {
        await waitForPersistedSettingsHydration();
        const response = await apiDetectSlicers();
        const settingsState = useSettingsStore.getState();
        let slicers = response.slicers;
        const customPath = settingsState.customSlicerPath.trim();
        if (customPath) {
          try {
            const customResponse = await apiValidateCustomSlicerPath({
              path: customPath,
            });
            slicers = mergeCustomSlicer(slicers, customResponse.slicer);
          } catch {
            // Saved custom paths are best-effort; auto-detection should still work.
          }
        }
        const lastId = settingsState.lastSlicerId;
        const slicerSoftware = settingsState.slicerSoftware;
        const restored = slicers.find((s) => s.id === lastId);
        const selectedSlicerId = resolveSelectedSlicerId(
          slicers,
          restored ? restored.id : null,
          slicerSoftware,
        );
        set({
          slicers,
          isDetecting: false,
          selectedSlicerId,
        });
      } catch (err) {
        set({
          isDetecting: false,
          error: slicerErrorToVisibleMessage(err, "切片软件检测失败"),
        });
      }
    },

    setSelectedSlicerId: (id: string | null) => {
      set({ selectedSlicerId: id });
      if (id) {
        const settingsState = useSettingsStore.getState();
        settingsState.setLastSlicerId(id);
        const softwareId = getSoftwareIdForDetectedSlicerId(id);
        if (softwareId && settingsState.slicerSoftware !== softwareId) {
          settingsState.setSlicerSoftware(softwareId);
        }
        void useSettingsStore.getState().syncToBackend();
      }
    },

    selectLaunchSlicerId: (id: string | null) => {
      set({ selectedSlicerId: id });
    },

    validateAndSaveCustomSlicerPath: async (path: string) => {
      const trimmed = path.trim();
      if (!trimmed) {
        set({
          customPathMessage: null,
          customPathError: "请输入切片软件 .app 路径",
        });
        return;
      }
      set({
        isValidatingCustomPath: true,
        customPathMessage: null,
        customPathError: null,
      });
      try {
        const response = await apiValidateCustomSlicerPath({ path: trimmed });
        if (!response.slicer) {
          throw new Error(response.message || "未识别到切片软件");
        }
        const settingsState = useSettingsStore.getState();
        settingsState.setCustomSlicerPath(trimmed);
        settingsState.setCustomSlicerId(response.slicer.id);
        settingsState.setLastSlicerId(response.slicer.id);
        const softwareId = getSoftwareIdForDetectedSlicerId(response.slicer.id);
        if (softwareId && settingsState.slicerSoftware !== softwareId) {
          settingsState.setSlicerSoftware(softwareId);
        }
        await settingsState.syncToBackend();
        set((state) => ({
          slicers: mergeCustomSlicer(state.slicers, response.slicer),
          selectedSlicerId: response.slicer?.id ?? state.selectedSlicerId,
          isValidatingCustomPath: false,
          customPathMessage: response.message,
          customPathError: null,
        }));
      } catch (err) {
        set({
          isValidatingCustomPath: false,
          customPathMessage: null,
          customPathError: slicerErrorToVisibleMessage(
            err,
            "切片软件路径校验失败",
          ),
        });
      }
    },

    clearCustomSlicerPath: () => {
      const settingsState = useSettingsStore.getState();
      settingsState.setCustomSlicerPath("");
      settingsState.setCustomSlicerId("");
      void settingsState.syncToBackend();
      set((state) => {
        const slicers = state.slicers.filter(
          (slicer) => !String(slicer.source ?? "").includes("custom"),
        );
        return {
          slicers,
          selectedSlicerId:
            state.selectedSlicerId &&
            slicers.some((slicer) => slicer.id === state.selectedSlicerId)
              ? state.selectedSlicerId
              : (slicers[0]?.id ?? null),
          customPathMessage: null,
          customPathError: null,
        };
      });
      void _get().detectSlicers();
    },

    freezeArtifactProvenance: (
      artifactSource: string,
      overrides?: Partial<ArtifactSourceProvenance>,
    ) => {
      const key = artifactSource.trim();
      const existing = _get().artifactProvenanceBySource[key];
      if (existing) {
        return existing;
      }
      const frozen = captureCurrentArtifactProvenance(overrides);
      if (key) {
        set((prev) => {
          const next = { ...prev.artifactProvenanceBySource, [key]: frozen };
          const keys = Object.keys(next);
          if (keys.length > MAX_FROZEN_ARTIFACTS) {
            for (const oldest of keys.slice(0, keys.length - MAX_FROZEN_ARTIFACTS)) {
              delete next[oldest];
            }
          }
          return { artifactProvenanceBySource: next };
        });
      }
      return frozen;
    },

    launchSlicer: async (
      artifactSource: string,
      slicerId?: string | null,
      context?: SlicerLaunchContext,
    ) => {
      const state = _get();
      const targetSlicerId = slicerId ?? state.selectedSlicerId;
      if (!targetSlicerId) {
        set({ error: "请先选择切片软件" });
        return;
      }
      set({ isLaunching: true, error: null, launchMessage: null });
      try {
        const settingsState = useSettingsStore.getState();
        const selectedSlicer = state.slicers.find(
          (slicer) => slicer.id === targetSlicerId,
        );
        const slicerPath =
          settingsState.customSlicerPath &&
          settingsState.customSlicerId === targetSlicerId &&
          String(selectedSlicer?.source ?? "").includes("custom")
            ? settingsState.customSlicerPath
            : undefined;
        const source = artifactSource.trim();
        // P1-9: Always prefer provenance frozen directly on converter state when this artifact
        // landed (immune to SlicerSelector unmount and 64-entry LRU eviction); fall back to
        // slicerStore cache only for non-converter sources.
        const storeFrozen = readConverterArtifactSource();
        const provenance =
          storeFrozen && storeFrozen.artifactSource === source
            ? storeFrozen
            : state.freezeArtifactProvenance(source, context);
        const resolvedTitle = provenance.title;
        const resolvedWorkId = provenance.workId;
        const projectId = provenance.projectId;
        const dirtyDraft = provenance.dirtyDraft;
        const revisionId = provenance.revisionId;
        const baseRevisionId = provenance.baseRevisionId;

        const response = await apiLaunchSlicer({
          slicer_id: targetSlicerId,
          ...(isApiFilesUrl(source)
            ? { download_url: source }
            : { file_path: source }),
          ...(slicerPath ? { slicer_path: slicerPath } : {}),
          ...(context?.opId ? { op_id: context.opId } : {}),
          ...(resolvedTitle ? { title: resolvedTitle } : {}),
          ...(provenance.mode ? { mode: provenance.mode } : {}),
          ...(resolvedWorkId ? { work_id: resolvedWorkId } : {}),
          ...(provenance.taskId ? { task_id: provenance.taskId } : {}),
          ...(projectId ? { project_id: projectId } : {}),
          ...(revisionId ? { revision_id: revisionId } : {}),
          ...(baseRevisionId ? { base_revision_id: baseRevisionId } : {}),
          ...(dirtyDraft !== undefined ? { dirty_draft: dirtyDraft } : {}),
          ...(context?.summary ? { summary: context.summary } : {}),
        });
        set({
          isLaunching: false,
          launchMessage: response.message,
          lastLibraryDelivery: response.library_delivery ?? null,
        });
      } catch (err) {
        const maybeResponse = (
          err as { response?: { data?: { library_delivery?: LibraryDeliverySummary | null } } }
        )?.response?.data;
        const delivery = maybeResponse?.library_delivery ?? null;
        const baseError = slicerErrorToVisibleMessage(err, "启动切片软件失败");
        set({
          isLaunching: false,
          lastLibraryDelivery: delivery,
          error: delivery
            ? `${baseError}（原件已安全保存至本地作品库，您可稍后重试打开切片软件）`
            : baseError,
        });
      }
    },

    clearMessage: () =>
      set({
        launchMessage: null,
        customPathMessage: null,
        customPathError: null,
        error: null,
      }),
  })
);
