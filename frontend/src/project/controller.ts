import { create } from "zustand";
import { flushDocumentGesture } from "../stores/converter/documentGestures";
import { useConverterStore, converterDocumentHistory } from "../stores/converter";
import { useProjectSessionStore, type ProjectSavePoint } from "../stores/projectSessionStore";
import { registerProjectUiProvenanceReader } from "../stores/generatedArtifactInvalidation";
import { useWidgetStore } from "../stores/widgetStore";
import { useSettingsStore } from "../stores/settingsStore";
import { captureProjectSettings } from "../stores/converter/project";
import { externalSpoolMaterial } from "../stores/converter/nativeMaterialSelection";
import { useWorkflowRuntime } from "./workflowRuntime";
import type { TabId } from "../types/widget";
import { projectAdapterRegistry } from "./adapters/registry";
import { parseProject } from "./archive";
import { exportProjectBundle, listProjectFiles, nativeProjects, prepareProjectSave, rememberProject, saveProjectFile, type OpenedProjectFile, type ProjectFileEntry } from "./files";
import { createProjectRevision, createProjectSnapshot, forkProjectSnapshot, newProjectIdentity } from "./identity";
import { createOpenRequestCoordinator } from "./openRequestCoordinator";
import { listRecoverySnapshots, removeRecoverySnapshot, saveRecoverySnapshot, type RecoveryRecord } from "./recoveryStore";
import type { ProjectSnapshot } from "./types";
import type { NativeImageImportPayload } from "./launcherBridge";
import { suggestedProjectName } from "./recentProjects";
import { attachProjectThumbnail } from "./thumbnail";
import { createRecoveryScheduler, isRecoveryRetryable } from "./recoveryScheduler";
import { tRuntime } from "../i18n/runtime";

export const PROJECT_TABS: Record<string, TabId> = {
  converter: "converter", calibration: "calibration", extractor: "extractor", "single-stage": "gradient-card-extract",
  "five-color": "five-color", "lut-manager": "lut-manager", "lut-compare": "lut-compare", "lut-details": "lut-details", vectorizer: "vectorizer", workshop: "workshop",
};
export function activeWorkflow(): string {
  const tab = useWidgetStore.getState().activeTab;
  if (tab === "gradient-card-generate") return "calibration";
  return Object.keys(PROJECT_TABS).find((kind) => PROJECT_TABS[kind] === tab) ?? "converter";
}
export const useProjectUi = create<{
  centerOpen: boolean; name: string; entry: ProjectFileEntry | null; entries: ProjectFileEntry[]; recoveries: RecoveryRecord[];
  notice: string | null; recoveryError: string | null; limited: string[]; draftId: string; activeWorkId: string | null;
}>(() => ({ centerOpen: false, name: "Untitled", entry: null, entries: [], recoveries: [], notice: null, recoveryError: null, limited: [], draftId: newProjectIdentity(), activeWorkId: null }));
registerProjectUiProvenanceReader(() => {
  const ui = useProjectUi.getState();
  return { activeWorkId: ui.activeWorkId, name: ui.name };
});
const touched = new Set<string>();
const coordinator = createOpenRequestCoordinator();
let suppressed = false;
let operation = false;
const recovery = createRecoveryScheduler({
  needed: () => useProjectSessionStore.getState().dirty,
  ready: () => {
    if (operation || suppressed) return false;
    try { for (const adapter of projectAdapterRegistry.all()) adapter.assertReadyToReplace?.(); return true; }
    catch { return false; }
  },
  save: recoverCurrentDraft,
  onError: error => {
    const message = error instanceof Error ? error.message : String(error);
    useProjectUi.setState({ recoveryError: isRecoveryRetryable(error) ? message : tRuntime("project_recovery_paused", { message }) });
  },
});
let stopTracking: (() => void) | null = null;
export function markProjectChanged(kind?: string) {
  if (suppressed) return;
  if (kind) touched.add(kind);
  if (kind === "converter") suggestCurrentProjectName();
  if (kind === "converter") useProjectSessionStore.getState().markDocumentChanged(kind, converterDocumentHistory.store.getState().position, newProjectIdentity());
  else useProjectSessionStore.getState().markDirty(newProjectIdentity());
  recovery.request();
}

function suggestCurrentProjectName() {
  const state = useConverterStore.getState();
  const name = suggestedProjectName(useProjectUi.getState().name, (state.imageFile ?? state.modelSurfaceFile ?? state.batchFiles[0])?.name.replace(/\.[^.]+$/, ""));
  if (name !== useProjectUi.getState().name) useProjectUi.setState({ name });
}

export function startProjectTracking(): () => void {
  if (stopTracking) return () => {};
  if (!Object.keys(useProjectSessionStore.getState().documentVersions).length) establishDocumentBaseline();
  const stops = projectAdapterRegistry.all().map((adapter) => adapter.subscribe?.(() => {
    if (adapter.kind === "converter" && !useProjectSessionStore.getState().activeProjectId && !touched.has("converter")) {
      const state = useConverterStore.getState();
      if (!state.imageFile && !state.modelSurfaceFile && !state.batchFiles.length) return;
    }
    markProjectChanged(adapter.kind);
  })).filter((stop): stop is () => void => Boolean(stop));
  stops.push(useSettingsStore.subscribe((next, previous) => {
    if (!useProjectSessionStore.getState().activeProjectId && !touched.size) return;
    const kinds = new Set([...(useProjectSessionStore.getState().snapshot?.manifest.workflowKinds ?? []), ...touched]);
    const usesDefaults = [...kinds].some((kind) => kind === "converter"
      ? !useConverterStore.getState().projectSettings
      : !useWorkflowRuntime.getState().workflows[kind]?.settings);
    const converter = useConverterStore.getState();
    const spoolChanged = kinds.has("converter") && !converter.projectSettings && next.externalSpoolSelections !== previous.externalSpoolSelections
      && externalSpoolMaterial(converter, next) !== externalSpoolMaterial(converter, previous);
    if (spoolChanged || (usesDefaults && JSON.stringify(captureProjectSettings(next)) !== JSON.stringify(captureProjectSettings(previous)))) markProjectChanged();
  }));
  stops.push(useWorkflowRuntime.subscribe((next, previous) => {
    if (next.workflows !== previous.workflows) markProjectChanged();
  }));
  stopTracking = () => { stops.forEach((stop) => stop()); recovery.stop(); stopTracking = null; };
  if (useProjectSessionStore.getState().dirty) recovery.request();
  return stopTracking;
}
function establishDocumentBaseline() {
  useProjectSessionStore.getState().setDocumentBaseline({ converter: converterDocumentHistory.store.getState().position });
}
export async function refreshProjects() {
  const [entries, recoveries] = await Promise.all([listProjectFiles(), listRecoverySnapshots()]);
  useProjectUi.setState({ entries: entries.sort((a, b) => Number(b.pinned) - Number(a.pinned) || b.lastOpenedAt.localeCompare(a.lastOpenedAt)), recoveries });
}
export async function captureCurrentProject(options?: { allowGenerating?: boolean }): Promise<{ snapshot: ProjectSnapshot; sequence: number; savePoint: ProjectSavePoint }> {
  // A drag can update the document before its next animation-frame notification.
  flushDocumentGesture();
  const session = useProjectSessionStore.getState();
  const sequence = session.changeSequence;
  const workflow = activeWorkflow();
  const kinds = new Set([...(session.snapshot?.manifest.workflowKinds ?? []), ...touched, workflow]);
  const limited = useProjectUi.getState().limited;
  const captures = [];
  for (const kind of kinds) {
    if (projectAdapterRegistry.get(kind) && !limited.includes(kind)) captures.push(await projectAdapterRegistry.capture(kind, options));
  }
  const preserved = Object.values(session.snapshot?.documents ?? {}).filter((doc) => !projectAdapterRegistry.get(doc.kind) || limited.includes(doc.kind));
  const preservedRefs = new Set(preserved.flatMap((doc) => doc.resourceRefs));
  const assets = [...captures.flatMap((item) => item.assets), ...Object.values(session.snapshot?.assets ?? {}).filter((asset) => preservedRefs.has(asset.assetId))];
  const snapshot = createProjectSnapshot({
    name: suggestedProjectName(useProjectUi.getState().name, captures.find((item) => item.document.kind === workflow)?.nameHint), workflowKinds: [...kinds], documents: [...captures.map((item) => item.document), ...preserved], assets,
    identity: { projectId: session.activeProjectId ?? useProjectUi.getState().draftId, revisionId: newProjectIdentity() },
  });
  const entry = captures.find((item) => item.document.kind === workflow)?.document.documentId;
  if (entry) { snapshot.manifest.entryDocumentId = entry; snapshot.project.entryDocumentId = entry; }
  await attachProjectThumbnail(snapshot, workflow, workflow === "converter" ? useConverterStore.getState().previewBaseImageUrl : null);
  flushDocumentGesture();
  if (useProjectSessionStore.getState().changeSequence !== sequence || useProjectSessionStore.getState().runtimeEpoch !== session.runtimeEpoch) throw new Error("The project changed while it was being captured. Save again to include the latest edits.");
  return { snapshot: session.snapshot ? createProjectRevision(session.snapshot, snapshot) : snapshot, sequence,
    savePoint: { runtimeEpoch: session.runtimeEpoch, documentVersions: { ...session.documentVersions } } };
}
async function run<T>(status: "opening" | "saving", action: () => Promise<T>): Promise<T> {
  if (operation) throw new Error("Wait for the current project operation to finish");
  operation = true;
  useProjectSessionStore.getState().setStatus(status);
  useProjectUi.setState({ notice: null });
  try { await recovery.settled(); return await action(); }
  catch (error) { useProjectSessionStore.getState().setStatus("error", error instanceof Error ? error.message : String(error)); throw error; }
  finally {
    operation = false;
    recovery.wake();
    if (useProjectSessionStore.getState().status !== "error") useProjectSessionStore.getState().setStatus("idle");
  }
}
export async function saveCurrentProject(saveAs = false): Promise<boolean> {
  recovery.request();
  const result = await run("saving", async () => {
    if (activeWorkflow() === "converter") suggestCurrentProjectName();
    const initialSession = useProjectSessionStore.getState();
    const initialUi = useProjectUi.getState();
    const lockedActiveProjectId = initialSession.activeProjectId;
    const lockedProjectId = initialSession.activeProjectId ?? initialUi.draftId;
    const lockedRuntimeEpoch = initialSession.runtimeEpoch;
    const lockedEntry = initialUi.entry;
    const lockedName = initialUi.name;
    const isOwnershipIntact = () => {
      const currentSession = useProjectSessionStore.getState();
      const currentUi = useProjectUi.getState();
      const currentProjectId = currentSession.activeProjectId ?? currentUi.draftId;
      return (
        currentSession.runtimeEpoch === lockedRuntimeEpoch
        && currentSession.activeProjectId === lockedActiveProjectId
        && currentProjectId === lockedProjectId
        && currentUi.entry === lockedEntry
      );
    };

    const destination = await prepareProjectSave(lockedEntry, saveAs, lockedName);
    if (destination === null) return false;
    if (!isOwnershipIntact()) return false;

    const captured = await captureCurrentProject();
    if (!isOwnershipIntact()) return false;

    const snapshot = saveAs ? forkProjectSnapshot(captured.snapshot, lockedName) : captured.snapshot;
    if (!saveAs && snapshot.project.projectId !== lockedProjectId) return false;

    converterDocumentHistory.checkpoint();
    if (!isOwnershipIntact()) return false;

    const result = await saveProjectFile(snapshot, lockedEntry, saveAs, destination, useProjectUi.getState().activeWorkId);
    if (!result) return false;
    let committed = false;
    if (result.persisted) {
      if (!isOwnershipIntact()) return false;
      if (saveAs) committed = useProjectSessionStore.getState().commitSavedFork(snapshot, captured.sequence, lockedActiveProjectId, captured.savePoint);
      else committed = useProjectSessionStore.getState().commitSavedSnapshot(snapshot, captured.sequence, captured.savePoint);
    }
    const clean = committed && !useProjectSessionStore.getState().dirty;
    if (committed) useProjectUi.setState({ ...(clean ? { name: snapshot.manifest.name } : {}), entry: result.entry, draftId: snapshot.project.projectId });
    useProjectUi.setState({ notice: result.persisted ? (clean ? "project_saved" : "project_saved_earlier") : "project_downloaded" });
    try { await saveRecoverySnapshot(snapshot); await refreshProjects(); useProjectUi.setState({ recoveryError: null }); }
    catch (error) { useProjectUi.setState({ recoveryError: String(error) }); }
    if (result.entry.catalogWarning) useProjectUi.setState({ recoveryError: result.entry.catalogWarning });
    return clean;
  });
  return result === true;
}
export async function exportCurrentProject() {
  return run("saving", async () => {
    const { snapshot } = await captureCurrentProject();
    const result = await exportProjectBundle(snapshot);
    if (result !== "canceled") useProjectUi.setState({ notice: result === "saved" ? "project_bundle_exported" : "project_bundle_downloaded" });
  });
}

/** File opens and recovery share one activation boundary; only their save points differ. */
async function restoreProjectSnapshot(snapshot: ProjectSnapshot, options: {
  dirty?: boolean;
  entry?: ProjectFileEntry | null;
  limited?: string[];
  activeWorkId?: string | null;
} = {}): Promise<void> {
  const { dirty = false, entry = null, limited = [], activeWorkId = null } = options;
  const epoch = useProjectSessionStore.getState().beginRuntimeEpoch();
  suppressed = true;
  try {
    await projectAdapterRegistry.restore(snapshot, {
      projectId: snapshot.project.projectId, revisionId: snapshot.project.revisionId,
      runtimeEpoch: epoch, isCurrent: () => useProjectSessionStore.getState().runtimeEpoch === epoch,
    }, limited);
    useProjectSessionStore.getState().activate(snapshot, {
      savedRevisionId: dirty ? null : snapshot.project.revisionId, dirty,
    });
    establishDocumentBaseline();
    touched.clear();
    useProjectUi.setState({ name: snapshot.manifest.name, entry, draftId: snapshot.project.projectId, activeWorkId, limited, centerOpen: false });
    const preferred = snapshot.documents[snapshot.project.entryDocumentId];
    const document = limited.includes(preferred?.kind)
      ? Object.values(snapshot.documents).find(doc => !limited.includes(doc.kind)) : preferred;
    useWidgetStore.getState().setActiveTab((document && PROJECT_TABS[document.kind]) ?? "converter");
  } finally { suppressed = false; }
}

export async function openProjectFile(opened: OpenedProjectFile, allowLimited = false): Promise<void> {
  await run("opening", async () => {
    if (!coordinator.claim(opened.requestId ?? null)) return;
    if (opened.requestId) await nativeProjects?.progress(opened.requestId, "opening");
    const snapshot = await parseProject(opened.bytes);
    const unknown = (await projectAdapterRegistry.unavailable(snapshot)).map((doc) => doc.kind);
    if (unknown.length && !allowLimited) throw new Error(`Unsupported project workspaces: ${unknown.join(", ")}`);
    await restoreProjectSnapshot(snapshot, {
      entry: opened.entry,
      limited: unknown,
      activeWorkId: opened.workId ?? null,
    });
    try {
      const entry = await rememberProject(snapshot, opened, unknown.length ? "limited" : "opened");
      useProjectUi.setState({ entry });
      await refreshProjects();
      if (entry.catalogWarning) useProjectUi.setState({ recoveryError: entry.catalogWarning });
    } catch (error) { useProjectUi.setState({ recoveryError: `Project opened; recent-file entry could not be updated: ${String(error)}` }); }
  }).catch(async error => {
    if (nativeProjects && opened.requestId) await nativeProjects.complete(opened.requestId, "failed");
    throw error;
  });
}
export function newProject(kind: string, name: string) {
  if (operation) return;
  for (const adapter of projectAdapterRegistry.all()) adapter.assertReadyToReplace?.();
  suppressed = true;
  try {
    for (const adapter of projectAdapterRegistry.all()) adapter.reset?.();
    useProjectSessionStore.getState().reset();
    establishDocumentBaseline();
    touched.clear(); touched.add(kind);
    useProjectUi.setState({ name: name.trim() || "Untitled", draftId: newProjectIdentity(), activeWorkId: null, entry: null, limited: [], centerOpen: false });
    useWidgetStore.getState().setActiveTab(PROJECT_TABS[kind] ?? "converter");
  } finally { suppressed = false; }
}
async function validateAndDecodeImageImport(
  file: File,
  payload: NativeImageImportPayload,
): Promise<void> {
  const bytes = payload.bytes;
  if (!(bytes instanceof Uint8Array) || bytes.byteLength < 12) {
    throw new Error("Image file is empty or truncated");
  }
  const fmt = payload.format.toLowerCase();
  if (fmt === "svg") {
    const text = new TextDecoder("utf-8", { fatal: false }).decode(bytes);
    if (typeof DOMParser !== "undefined") {
      const doc = new DOMParser().parseFromString(text, "image/svg+xml");
      const rootTag = doc.documentElement?.localName?.toLowerCase();
      if (doc.querySelector("parsererror") || rootTag !== "svg") {
        throw new Error("Invalid or malformed SVG document");
      }
    } else if (!/<svg(?=[\s/>])/i.test(text)) {
      throw new Error("Invalid SVG document");
    }
    return;
  }

  if (fmt === "png") {
    // Valid PNG requires 8-byte signature + at least 25-byte IHDR chunk (length+type+13-byte data+crc)
    if (
      bytes.byteLength < 33 ||
      bytes[0] !== 0x89 || bytes[1] !== 0x50 || bytes[2] !== 0x4e || bytes[3] !== 0x47 ||
      bytes[4] !== 0x0d || bytes[5] !== 0x0a || bytes[6] !== 0x1a || bytes[7] !== 0x0a ||
      bytes[12] !== 0x49 || bytes[13] !== 0x48 || bytes[14] !== 0x44 || bytes[15] !== 0x52
    ) {
      throw new Error("Corrupted or truncated PNG image");
    }
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const width = view.getUint32(16, false);
    const height = view.getUint32(20, false);
    if (width === 0 || height === 0) {
      throw new Error("PNG image has invalid zero dimensions");
    }
  } else if (fmt === "jpeg" || fmt === "jpg") {
    if (bytes.byteLength < 16 || bytes[0] !== 0xff || bytes[1] !== 0xd8 || bytes[2] !== 0xff) {
      throw new Error("Corrupted or truncated JPEG image");
    }
  } else if (fmt === "webp") {
    if (
      bytes.byteLength < 20 ||
      bytes[0] !== 0x52 || bytes[1] !== 0x49 || bytes[2] !== 0x46 || bytes[3] !== 0x46 ||
      bytes[8] !== 0x57 || bytes[9] !== 0x45 || bytes[10] !== 0x42 || bytes[11] !== 0x50
    ) {
      throw new Error("Corrupted or truncated WebP image");
    }
  } else {
    throw new Error(`Unsupported image format: ${payload.format}`);
  }

  if (typeof createImageBitmap === "function") {
    const bitmap = await createImageBitmap(file);
    try {
      if (!bitmap.width || !bitmap.height) {
        throw new Error("Decoded image has zero dimensions");
      }
    } finally {
      bitmap.close?.();
    }
  }
}

export async function openDraftFromImage(payload: NativeImageImportPayload): Promise<{ workId: string }> {
  return run("opening", async () => {
    if (!coordinator.claim(payload.requestId)) {
      throw new Error(`Duplicate image import request ${payload.requestId} already claimed`);
    }
    for (const adapter of projectAdapterRegistry.all()) adapter.assertReadyToReplace?.();

    // P1-5: Decode & verify image BEFORE resetting workspace so bad images never wipe current canvas!
    const bytesCopy = new Uint8Array(payload.bytes.byteLength);
    bytesCopy.set(payload.bytes);
    const file = new File([bytesCopy], payload.filename, { type: payload.mimeType });
    await validateAndDecodeImageImport(file, payload);

    const baseName = payload.filename.replace(/\.[^.]+$/, "").trim() || "Untitled";
    const prevUiState = useProjectUi.getState();
    const prevUiSnapshot = {
      name: prevUiState.name,
      draftId: prevUiState.draftId,
      activeWorkId: prevUiState.activeWorkId,
      entry: prevUiState.entry,
      limited: prevUiState.limited,
      centerOpen: prevUiState.centerOpen,
    };
    const prevTab = useWidgetStore.getState().activeTab;
    const prevTouched = new Set(touched);
    const prevSessionState = { ...useProjectSessionStore.getState() };
    // P1-5: Snapshot full converter canvas & closure history state before touching anything.
    // Delay clearing history/session until setImageFile succeeds so any failure leaves
    // past/future undo stack, dirty flag, revisionId, and canvas 100% intact.
    const prevConverterState = { ...useConverterStore.getState() };
    const prevHistorySnapshot = converterDocumentHistory.captureSnapshot();

    suppressed = true;
    try {
      const adapters = projectAdapterRegistry.all();
      const converterAdapter = adapters.find((adapter) => adapter.kind === "converter");
      const otherAdapters = adapters.filter((adapter) => adapter.kind !== "converter");
      converterDocumentHistory.replaceRuntime(() => {
        converterAdapter?.reset?.();
        const converter = useConverterStore.getState();
        converter.setImageFile(file);
        if (typeof converter.setEnableCloisonne === "function") {
          converter.setEnableCloisonne(payload.mode === "cloisonne");
        }
      });
      // Defer destructive reset of other workspaces until converter image load succeeds,
      // so a failed setImageFile leaves vectorize/other workspace state completely intact.
      for (const adapter of otherAdapters) adapter.reset?.();
      useProjectSessionStore.getState().reset();
      establishDocumentBaseline();
      touched.clear();
      touched.add("converter");
      useProjectUi.setState({
        name: baseName,
        draftId: newProjectIdentity(),
        activeWorkId: payload.workId,
        entry: null,
        limited: [],
        centerOpen: false,
      });
      useWidgetStore.getState().setActiveTab("converter");
    } catch (error) {
      // P1-5: Complete rollback of canvas, mode switches, real undo/redo closure stack,
      // full session state (including unsaved drafts with snapshot === null), and UI!
      converterDocumentHistory.replaceRuntime(() => {
        const currentConverter = useConverterStore.getState();
        if (typeof currentConverter.commitProjectRestore === "function") {
          currentConverter.commitProjectRestore(prevConverterState);
        } else {
          useConverterStore.setState(prevConverterState);
        }
      });
      converterDocumentHistory.restoreSnapshot(prevHistorySnapshot);
      useProjectSessionStore.setState(prevSessionState);
      touched.clear();
      for (const item of prevTouched) touched.add(item);
      useProjectUi.setState(prevUiSnapshot);
      useWidgetStore.getState().setActiveTab(prevTab);
      throw error;
    } finally {
      suppressed = false;
    }
    markProjectChanged("converter");
    return { workId: payload.workId };
  });
}
/** Activate an independent forked flat-copy project, unbinding any original file handle. */
export function activateForkedProjectCopy(forkedSnapshot: ProjectSnapshot): boolean {
  const status = useProjectSessionStore.getState().status;
  if (operation || status === "saving" || status === "opening" || status === "recovering") {
    return false;
  }
  for (const adapter of projectAdapterRegistry.all()) adapter.assertReadyToReplace?.();
  suppressed = true;
  try {
    useProjectSessionStore.getState().activate(forkedSnapshot, {
      savedRevisionId: null,
      dirty: true,
    });
    useConverterStore.setState({
      workshopForm: null,
      sessionId: null,
      modelUrl: null,
      previewGlbUrl: null,
      downloadUrl: null,
      threemfDiskPath: null,
    });
    converterDocumentHistory.reset();
    establishDocumentBaseline();
    touched.clear();
    touched.add("converter");
    useProjectUi.setState({
      name: forkedSnapshot.manifest.name,
      entry: null,
      draftId: forkedSnapshot.project.projectId,
      activeWorkId: null,
      limited: [],
      centerOpen: false,
    });
    useWidgetStore.getState().setActiveTab("converter");
    return true;
  } finally { suppressed = false; }
}
/** Reopen a previously preserved original project, restoring its workflow state, save point, and file binding. */
export function reopenPreservedProject(
  projectId: string,
  options?: { confirmDiscard?: () => boolean },
): ProjectSnapshot | null {
  const sessionState = useProjectSessionStore.getState();
  const status = sessionState.status;
  if (operation || status === "saving" || status === "opening" || status === "recovering") {
    return null;
  }
  if (sessionState.dirty && options?.confirmDiscard && !options.confirmDiscard()) {
    return null;
  }
  for (const adapter of projectAdapterRegistry.all()) adapter.assertReadyToReplace?.();
  suppressed = true;
  try {
    // Snapshot the current active (flat copy) project before switching so dirty edits remain recoverable.
    if (sessionState.snapshot && sessionState.activeProjectId && sessionState.activeProjectId !== projectId) {
      const liveConverter = useConverterStore.getState();
      const preservedFlatConverter: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(liveConverter)) {
        if (typeof v !== "function") preservedFlatConverter[k] = v;
      }
      const liveUi = useProjectUi.getState();
      const preservedFlatUi = {
        entry: liveUi.entry,
        name: liveUi.name,
        draftId: liveUi.draftId,
        activeWorkId: liveUi.activeWorkId,
        limited: [...liveUi.limited],
      };
      const currentId = sessionState.activeProjectId;
      useProjectSessionStore.setState((s) => ({
        preservedSnapshots: {
          ...s.preservedSnapshots,
          [currentId]: structuredClone(sessionState.snapshot!),
        },
        preservedMeta: {
          ...s.preservedMeta,
          [currentId]: {
            dirty: s.dirty,
            savedRevisionId: s.savedRevisionId,
            documentVersions: { ...s.documentVersions },
            savedDocumentVersions: s.savedDocumentVersions ? { ...s.savedDocumentVersions } : null,
            restoreWorkflow: () => {
              useConverterStore.setState(preservedFlatConverter as Partial<typeof liveConverter>);
              useProjectUi.setState(preservedFlatUi);
            },
          },
        },
      }));
    }
    const restored = useProjectSessionStore.getState().reopenPreservedProject(projectId);
    if (restored) {
      converterDocumentHistory.reset();
      touched.clear();
      useWidgetStore.getState().setActiveTab("converter");
    }
    return restored;
  } finally { suppressed = false; }
}
export async function recoverProject(record: RecoveryRecord) {
  await run("opening", async () => {
    const unavailable = (await projectAdapterRegistry.unavailable(record.snapshot)).map((doc) => doc.kind);
    if (unavailable.length) throw new Error(`Install the required workspace versions before recovering: ${unavailable.join(", ")}`);
    await restoreProjectSnapshot(record.snapshot, { dirty: true });
    recovery.request();
  });
}
async function recoverCurrentDraft() {
  const epoch = useProjectSessionStore.getState().runtimeEpoch;
  try {
    const { snapshot, sequence } = await captureCurrentProject();
    await saveRecoverySnapshot(snapshot);
    if (useProjectSessionStore.getState().runtimeEpoch !== epoch) return;
    useProjectSessionStore.getState().setRecoveryRevision(snapshot.project.revisionId);
    const older = (await listRecoverySnapshots()).filter((item) => item.projectId === snapshot.project.projectId).slice(3);
    await Promise.all(older.map((record) => removeRecoverySnapshot(record.projectId, record.revisionId)));
    if (useProjectSessionStore.getState().runtimeEpoch !== epoch) return;
    useProjectUi.setState({ recoveryError: null });
    if (useProjectSessionStore.getState().changeSequence !== sequence) recovery.request();
  } catch (error) {
    if (useProjectSessionStore.getState().runtimeEpoch === epoch) throw error;
  }
}
