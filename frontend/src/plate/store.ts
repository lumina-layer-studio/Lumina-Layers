import { createStore } from "zustand/vanilla";
import { applyProjectCommand, validateDocument } from "./document";
import type { DerivedResult, ProjectCommand, ProjectDocument, ProjectHistory, TaskIdentity } from "./types";

export const HISTORY_MAX_STEPS = 100;
export const HISTORY_MAX_ASSET_BYTES = 256 * 1024 * 1024;
export const HISTORY_MAX_BYTES = HISTORY_MAX_ASSET_BYTES;

export type AssetSizeLookup = (assetId: string) => number | undefined;

const docJsonByteCache = new WeakMap<ProjectDocument, number>();

function documentJsonBytes(doc: ProjectDocument): number {
  const cached = docJsonByteCache.get(doc);
  if (cached !== undefined) return cached;
  const size = new TextEncoder().encode(JSON.stringify(doc)).byteLength;
  docJsonByteCache.set(doc, size);
  return size;
}

export function collectDocumentAssetIds(doc: ProjectDocument): string[] {
  const ids: string[] = [];
  for (const source of doc.sources) {
    ids.push(source.sha256);
  }
  for (const obj of doc.objects) {
    ids.push(obj.workingImage.assetId);
    if (obj.editorCheckpointAssetId) ids.push(obj.editorCheckpointAssetId);
    if (obj.converterSettings?.heightmapAssetId) ids.push(obj.converterSettings.heightmapAssetId);
    for (const edit of obj.colorEdits) {
      ids.push(edit.maskAssetId);
    }
  }
  return ids;
}

function resolveAssetByteSize(
  id: string,
  doc: ProjectDocument,
  getAssetSize?: AssetSizeLookup,
): number {
  const live = getAssetSize?.(id);
  if (typeof live === "number" && Number.isFinite(live) && live >= 0) return live;
  const source = doc.sources.find((s) => s.sha256 === id);
  if (source && typeof source.byteLength === "number") return source.byteLength;
  return 0;
}

function collectReferencedAssetSizes(
  documents: readonly ProjectDocument[],
  getAssetSize?: AssetSizeLookup,
): number {
  let docBytes = 2;
  const seenAssets = new Set<string>();
  let assetBytes = 0;
  for (let i = 0; i < documents.length; i += 1) {
    const doc = documents[i];
    docBytes += documentJsonBytes(doc) + (i > 0 ? 1 : 0);
    for (const id of collectDocumentAssetIds(doc)) {
      if (!seenAssets.has(id)) {
        seenAssets.add(id);
        assetBytes += resolveAssetByteSize(id, doc, getAssetSize);
      }
    }
  }
  return docBytes + assetBytes;
}

export function validateProjectHistory(history: ProjectHistory, projectId: string): void {
  for (const entries of [history.past, history.future]) {
    if (!Array.isArray(entries) || entries.length > HISTORY_MAX_STEPS ||
        new TextEncoder().encode(JSON.stringify(entries)).byteLength > HISTORY_MAX_BYTES) {
      throw new Error("Project history exceeds the supported budget");
    }
    for (const document of entries) {
      validateDocument(document);
      if (document.id !== projectId) throw new Error("History belongs to another project");
    }
  }
}

export function freezeTree<T>(value: T): T {
  if (value && typeof value === "object" && !Object.isFrozen(value)) {
    Object.values(value).forEach(freezeTree);
    Object.freeze(value);
  }
  return value;
}

function snapshot(document: ProjectDocument): ProjectDocument {
  validateDocument(document);
  return freezeTree(structuredClone(document));
}

interface BoundedHistoryResult {
  entries: ProjectDocument[];
  truncatedCount: number;
  estimatedBytes: number;
}

function boundedHistoryWithStats(
  documents: ProjectDocument[],
  getAssetSize?: AssetSizeLookup,
  peerEntries: readonly ProjectDocument[] = [],
): BoundedHistoryResult {
  const stepTrimmed = documents.length > HISTORY_MAX_STEPS ? documents.length - HISTORY_MAX_STEPS : 0;
  const kept = documents.slice(-HISTORY_MAX_STEPS);
  let docBytes = 2;
  const seenAssets = new Set<string>();
  let assetBytes = 0;

  for (const peer of peerEntries) {
    docBytes += documentJsonBytes(peer) + 1;
    for (const id of collectDocumentAssetIds(peer)) {
      if (!seenAssets.has(id)) {
        seenAssets.add(id);
        assetBytes += resolveAssetByteSize(id, peer, getAssetSize);
      }
    }
  }

  for (let index = kept.length - 1; index >= 0; index--) {
    const doc = kept[index];
    docBytes += documentJsonBytes(doc) + (index < kept.length - 1 ? 1 : 0);
    for (const id of collectDocumentAssetIds(doc)) {
      if (!seenAssets.has(id)) {
        seenAssets.add(id);
        assetBytes += resolveAssetByteSize(id, doc, getAssetSize);
      }
    }
    if (docBytes + assetBytes > HISTORY_MAX_BYTES) {
      const keepStart =
        index === kept.length - 1 && documentJsonBytes(doc) + 2 <= HISTORY_MAX_BYTES
          ? index
          : index + 1;
      const sliced = kept.slice(keepStart);
      return {
        entries: sliced,
        truncatedCount: stepTrimmed + keepStart,
        estimatedBytes: collectReferencedAssetSizes([...sliced, ...peerEntries], getAssetSize),
      };
    }
  }
  return {
    entries: kept,
    truncatedCount: stepTrimmed,
    estimatedBytes: docBytes + assetBytes,
  };
}

interface ProjectState {
  document: ProjectDocument;
  projectEpoch: number;
  selectedObjectId: string | null;
  past: ProjectDocument[];
  future: ProjectDocument[];
  historyTruncatedTotal: number;
  historyEstimatedBytes: number;
  generations: Record<string, number>;
  derived: Record<string, DerivedResult>;
  savedDocument: ProjectDocument | null;
  execute: (command: ProjectCommand) => void;
  syncDocumentInPlace: (command: ProjectCommand) => void;
  select: (objectId: string | null) => void;
  undo: () => void;
  redo: () => void;
  replace: (document: ProjectDocument, history?: ProjectHistory) => void;
  markSaved: (captured: ProjectDocument) => void;
  beginTask: (objectId: string) => TaskIdentity;
  finishTask: (task: TaskIdentity, artifacts: Record<string, string>) => boolean;
  failTask: (task: TaskIdentity, message: string) => boolean;
}

function serializeObjectForGeneration(object: ProjectDocument["objects"][number] | undefined): string {
  if (!object) return "";
  const { toolDrafts: _ignored, ...rest } = object;
  return JSON.stringify(rest);
}

/** A project owns its document/history; selection and asynchronous output are runtime-only. */
export function createProjectStore(
  initial: ProjectDocument,
  options?: { getAssetSize?: AssetSizeLookup },
) {
  const getAssetSize = options?.getAssetSize;
  let clock = 0;
  let taskSequence = 0;
  const first = snapshot(initial);
  return createStore<ProjectState>((set, get) => {
    function reconcile(document: ProjectDocument, reset = false) {
      const current = get();
      const plateChanged = reset || JSON.stringify(document.plate) !== JSON.stringify(current.document.plate);
      const oldObjects = new Map(current.document.objects.map(object => [object.id, object]));
      const generations: Record<string, number> = Object.create(null);
      const derived: Record<string, DerivedResult> = Object.create(null);
      for (const object of document.objects) {
        const changed =
          plateChanged ||
          serializeObjectForGeneration(object) !== serializeObjectForGeneration(oldObjects.get(object.id));
        generations[object.id] = changed ? ++clock : current.generations[object.id];
        derived[object.id] = changed ? {
          status: "dirty", task: null,
          artifacts: reset ? {} : { ...current.derived[object.id]?.artifacts }, error: null,
        } : current.derived[object.id];
      }
      const selectedObjectId = document.objects.some(object => object.id === current.selectedObjectId)
        ? current.selectedObjectId : null;
      return { document, generations, derived, selectedObjectId };
    }

    function ownsTask(task: TaskIdentity): boolean {
      const state = get();
      return state.document.id === task.projectId &&
        state.generations[task.objectId] === task.generation &&
        state.derived[task.objectId]?.task?.taskId === task.taskId &&
        state.derived[task.objectId]?.status === "processing";
    }

    return {
      document: first,
      projectEpoch: 0,
      selectedObjectId: null,
      past: [], future: [], historyTruncatedTotal: 0, historyEstimatedBytes: 0, savedDocument: null,
      generations: Object.fromEntries(first.objects.map(object => [object.id, ++clock])),
      derived: Object.fromEntries(first.objects.map(object => [object.id, {
        status: "dirty", task: null, artifacts: {}, error: null,
      }])),
      execute(command) {
        const current = get();
        const changed = applyProjectCommand(current.document, command);
        if (changed === current.document) return;
        const nextPast = boundedHistoryWithStats([...current.past, current.document], getAssetSize);
        set({
          ...reconcile(snapshot(changed)),
          past: nextPast.entries,
          future: [],
          historyTruncatedTotal: current.historyTruncatedTotal + nextPast.truncatedCount,
          historyEstimatedBytes: nextPast.estimatedBytes,
        });
      },
      syncDocumentInPlace(command) {
        const current = get();
        const changed = applyProjectCommand(current.document, command);
        if (changed === current.document) return;
        set({ ...reconcile(snapshot(changed)) });
      },
      select(objectId) {
        if (objectId !== null && !get().document.objects.some(object => object.id === objectId)) {
          throw new Error("Object no longer exists");
        }
        set({ selectedObjectId: objectId });
      },
      undo() {
        const current = get();
        const previous = current.past.at(-1);
        if (!previous) return;
        const remainingPast = current.past.slice(0, -1);
        const nextFuture = boundedHistoryWithStats([...current.future, current.document], getAssetSize, remainingPast);
        set({
          ...reconcile(previous),
          past: remainingPast,
          future: nextFuture.entries,
          historyTruncatedTotal: current.historyTruncatedTotal + nextFuture.truncatedCount,
          historyEstimatedBytes: collectReferencedAssetSizes([...remainingPast, ...nextFuture.entries], getAssetSize),
        });
      },
      redo() {
        const current = get();
        const next = current.future.at(-1);
        if (!next) return;
        const remainingFuture = current.future.slice(0, -1);
        const nextPast = boundedHistoryWithStats([...current.past, current.document], getAssetSize, remainingFuture);
        set({
          ...reconcile(next),
          past: nextPast.entries,
          future: remainingFuture,
          historyTruncatedTotal: current.historyTruncatedTotal + nextPast.truncatedCount,
          historyEstimatedBytes: collectReferencedAssetSizes([...nextPast.entries, ...remainingFuture], getAssetSize),
        });
      },
      replace(document, history = { past: [], future: [] }) {
        const restored = snapshot(document);
        validateProjectHistory(history, restored.id);
        const restoredPast = history.past.map(snapshot);
        const restoredFuture = history.future.map(snapshot);
        set({
          ...reconcile(restored, true),
          projectEpoch: get().projectEpoch + 1,
          selectedObjectId: null,
          past: restoredPast,
          future: restoredFuture,
          historyTruncatedTotal: 0,
          historyEstimatedBytes: collectReferencedAssetSizes([...restoredPast, ...restoredFuture], getAssetSize),
          savedDocument: restored,
        });
      },
      markSaved(captured) {
        if (captured.id === get().document.id) set({ savedDocument: snapshot(captured) });
      },
      beginTask(objectId) {
        const current = get();
        if (!current.document.objects.some(object => object.id === objectId)) throw new Error("Object no longer exists");
        const task: TaskIdentity = freezeTree({ projectId: current.document.id, objectId,
          generation: current.generations[objectId], taskId: String(++taskSequence) });
        set({ derived: { ...current.derived, [objectId]: {
          status: "processing", task, artifacts: { ...current.derived[objectId]?.artifacts }, error: null,
        } } });
        return task;
      },
      finishTask(task, artifacts) {
        if (!ownsTask(task)) return false;
        if (Object.values(artifacts).some(url => !url.startsWith("/") || url.startsWith("//"))) {
          throw new Error("Artifact URLs must be relative to the application origin");
        }
        set({ derived: { ...get().derived, [task.objectId]: {
          status: "ready", task: null, artifacts: { ...artifacts }, error: null,
        } } });
        return true;
      },
      failTask(task, message) {
        if (!ownsTask(task)) return false;
        set({ derived: { ...get().derived, [task.objectId]: {
          ...get().derived[task.objectId], status: "failed", task: null, error: message,
        } } });
        return true;
      },
    };
  });
}

export function hasUnsavedChanges(state: Pick<ProjectState, "document" | "savedDocument">): boolean {
  return JSON.stringify(state.document) !== JSON.stringify(state.savedDocument);
}
