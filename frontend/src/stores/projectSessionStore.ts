import { create } from "zustand";
import {
  PROJECT_CONTAINER_VERSION,
  PROJECT_FORMAT,
  PROJECT_SCHEMA_VERSION,
  type ProjectSnapshot,
  type WorkflowDocument,
} from "../project/types";

export type ProjectSessionStatus =
  | "idle"
  | "opening"
  | "saving"
  | "recovering"
  | "error";

export interface ProjectSavePoint {
  runtimeEpoch: number;
  documentVersions: Record<string, string>;
}

export interface PreservedProjectMeta {
  dirty: boolean;
  savedRevisionId: string | null;
  documentVersions: Record<string, string>;
  savedDocumentVersions: Record<string, string> | null;
  restoreWorkflow?: () => void;
}

function sameVersions(left: Record<string, string>, right: Record<string, string>) {
  return Object.keys(left).length === Object.keys(right).length
    && Object.keys(left).every(key => left[key] === right[key]);
}

function savedState(current: ProjectSessionState, snapshot: ProjectSnapshot, sequence: number, point?: ProjectSavePoint) {
  if (point ? current.runtimeEpoch !== point.runtimeEpoch : current.changeSequence !== sequence) return null;
  const savedDocumentVersions = { ...(point?.documentVersions ?? current.documentVersions) };
  const dirty = !sameVersions(current.documentVersions, savedDocumentVersions);
  return {
    activeProjectId: snapshot.manifest.projectId,
    revisionId: dirty ? current.revisionId : snapshot.manifest.revisionId,
    savedRevisionId: snapshot.manifest.revisionId,
    dirty, snapshot, savedDocumentVersions,
    lastError: null,
  };
}

export interface ProjectSessionState {
  activeProjectId: string | null;
  revisionId: string | null;
  savedRevisionId: string | null;
  dirty: boolean;
  recoveryRevisionId: string | null;
  /** Monotonic edit generation used to reject stale async saves. */
  changeSequence: number;
  documentVersions: Record<string, string>;
  savedDocumentVersions: Record<string, string> | null;
  runtimeEpoch: number;
  status: ProjectSessionStatus;
  lastError: string | null;
  snapshot: ProjectSnapshot | null;
  preservedSnapshots: Record<string, ProjectSnapshot>;
  preservedMeta: Record<string, PreservedProjectMeta>;
  activate: (
    snapshot: ProjectSnapshot,
    options?: { savedRevisionId?: string | null; dirty?: boolean },
  ) => void;
  forkAsNewProject: (options: {
    copyId: string;
    copyNameSuffix?: string;
    ensureOriginalDocuments?: (
      documents: Record<string, WorkflowDocument>,
    ) => Record<string, WorkflowDocument>;
    transformForkDocuments?: (
      documents: Record<string, WorkflowDocument>,
    ) => Record<string, WorkflowDocument>;
    preserveMeta?: {
      restoreWorkflow?: () => void;
    };
  }) => {
    originalProjectId: string | null;
    originalSnapshot: ProjectSnapshot | null;
    forkedSnapshot: ProjectSnapshot;
  };
  reopenPreservedProject: (projectId: string) => ProjectSnapshot | null;
  markSaved: (revisionId: string) => void;
  markDirty: (revisionId: string) => void;
  markDocumentChanged: (kind: string, version: string, revisionId: string) => void;
  setDocumentBaseline: (versions: Record<string, string>) => void;
  commitSavedSnapshot: (
    snapshot: ProjectSnapshot,
    expectedChangeSequence: number,
    point?: ProjectSavePoint,
  ) => boolean;
  /** Commit a Save As result only if the source project stayed active. */
  commitSavedFork: (
    snapshot: ProjectSnapshot,
    expectedChangeSequence: number,
    expectedProjectId: string | null,
    point?: ProjectSavePoint,
  ) => boolean;
  setRecoveryRevision: (revisionId: string | null) => void;
  setStatus: (status: ProjectSessionStatus, error?: string | null) => void;
  beginRuntimeEpoch: () => number;
  reset: () => void;
}

const INITIAL_STATE: Omit<
  ProjectSessionState,
  | "activate"
  | "forkAsNewProject"
  | "reopenPreservedProject"
  | "markSaved"
  | "markDirty"
  | "markDocumentChanged"
  | "setDocumentBaseline"
  | "commitSavedSnapshot"
  | "commitSavedFork"
  | "setRecoveryRevision"
  | "setStatus"
  | "beginRuntimeEpoch"
  | "reset"
> = {
  activeProjectId: null,
  revisionId: null,
  savedRevisionId: null,
  dirty: false,
  recoveryRevisionId: null,
  changeSequence: 0,
  documentVersions: {},
  savedDocumentVersions: {},
  runtimeEpoch: 0,
  status: "idle",
  lastError: null,
  snapshot: null,
  preservedSnapshots: {},
  preservedMeta: {},
};

function cloneWorkflowDocuments(
  docs: Record<string, WorkflowDocument>,
): Record<string, WorkflowDocument> {
  const cloned: Record<string, WorkflowDocument> = {};
  for (const [key, doc] of Object.entries(docs)) {
    cloned[key] = {
      ...doc,
      payload: JSON.parse(JSON.stringify(doc.payload)),
      inputRevisionIds: [...doc.inputRevisionIds],
      resourceRefs: [...doc.resourceRefs],
      requiredCapabilities: [...doc.requiredCapabilities],
    };
  }
  return cloned;
}

function cloneProjectSnapshot(snapshot: ProjectSnapshot): ProjectSnapshot {
  const assets: ProjectSnapshot["assets"] = {};
  for (const [key, asset] of Object.entries(snapshot.assets)) {
    assets[key] = { ...asset, data: new Uint8Array(asset.data) };
  }
  return {
    manifest: {
      ...snapshot.manifest,
      workflowKinds: [...snapshot.manifest.workflowKinds],
      documents: snapshot.manifest.documents.map((d) => ({ ...d })),
      resources: snapshot.manifest.resources.map((r) => ({ ...r })),
      thumbnail: snapshot.manifest.thumbnail ? { ...snapshot.manifest.thumbnail } : null,
      requiredCapabilities: [...snapshot.manifest.requiredCapabilities],
      degradedFields: [...snapshot.manifest.degradedFields],
      warnings: [...snapshot.manifest.warnings],
    },
    project: {
      ...snapshot.project,
      workflowKinds: [...snapshot.project.workflowKinds],
      documentIds: [...snapshot.project.documentIds],
      resourceRefs: [...snapshot.project.resourceRefs],
    },
    documents: cloneWorkflowDocuments(snapshot.documents),
    assets,
    thumbnail: snapshot.thumbnail
      ? { ...snapshot.thumbnail, data: new Uint8Array(snapshot.thumbnail.data) }
      : null,
  };
}

export const useProjectSessionStore = create<ProjectSessionState>((set, get) => ({
  ...INITIAL_STATE,
  activate: (snapshot, options = {}) => {
    set({
      activeProjectId: snapshot.manifest.projectId,
      revisionId: snapshot.manifest.revisionId,
      savedRevisionId:
        options.savedRevisionId === undefined ? null : options.savedRevisionId,
      dirty:
        options.dirty ??
        options.savedRevisionId !== snapshot.manifest.revisionId,
      lastError: null,
      snapshot,
      changeSequence: get().changeSequence + 1,
      runtimeEpoch: get().runtimeEpoch + 1,
      documentVersions: {},
      savedDocumentVersions: null,
    });
  },
  forkAsNewProject: ({
    copyId,
    copyNameSuffix = " (Flat Copy)",
    ensureOriginalDocuments,
    transformForkDocuments,
    preserveMeta,
  }) => {
    const current = get();
    const nowIso = new Date().toISOString();
    const originalProjectId = current.activeProjectId;
    let originalSnapshot: ProjectSnapshot | null = null;

    if (current.snapshot) {
      originalSnapshot = cloneProjectSnapshot(current.snapshot);
      if (ensureOriginalDocuments) {
        originalSnapshot.documents = ensureOriginalDocuments(originalSnapshot.documents);
      }
      const metaRecord: PreservedProjectMeta = {
        dirty: current.dirty,
        savedRevisionId: current.savedRevisionId,
        documentVersions: { ...current.documentVersions },
        savedDocumentVersions: current.savedDocumentVersions
          ? { ...current.savedDocumentVersions }
          : null,
        restoreWorkflow: preserveMeta?.restoreWorkflow,
      };
      set((state) => ({
        preservedSnapshots: {
          ...state.preservedSnapshots,
          [originalSnapshot!.manifest.projectId]: originalSnapshot!,
        },
        preservedMeta: {
          ...state.preservedMeta,
          [originalSnapshot!.manifest.projectId]: metaRecord,
        },
      }));
    }

    const baseDocs = originalSnapshot
      ? cloneWorkflowDocuments(originalSnapshot.documents)
      : {
          converter: {
            documentId: "converter",
            kind: "converter",
            schemaVersion: 1,
            payload: {},
            inputRevisionIds: [],
            resourceRefs: [],
            requiredCapabilities: [],
          },
        };
    const forkedDocs = transformForkDocuments ? transformForkDocuments(baseDocs) : baseDocs;
    const forkRevisionId = `${copyId}-rev-1`;
    const baseName = originalSnapshot?.manifest.name || "Untitled";
    const forkName = `${baseName}${copyNameSuffix}`;
    const forkedSnapshot: ProjectSnapshot = originalSnapshot
      ? {
          ...cloneProjectSnapshot(originalSnapshot),
          manifest: {
            ...cloneProjectSnapshot(originalSnapshot).manifest,
            projectId: copyId,
            revisionId: forkRevisionId,
            name: forkName,
            createdAt: nowIso,
            modifiedAt: nowIso,
          },
          project: {
            ...cloneProjectSnapshot(originalSnapshot).project,
            projectId: copyId,
            revisionId: forkRevisionId,
            name: forkName,
            sourceProjectId: originalSnapshot.manifest.projectId,
            sourceRevisionId: originalSnapshot.manifest.revisionId,
          },
          documents: forkedDocs,
        }
      : {
          manifest: {
            format: PROJECT_FORMAT,
            containerVersion: PROJECT_CONTAINER_VERSION,
            schemaVersion: PROJECT_SCHEMA_VERSION,
            projectId: copyId,
            revisionId: forkRevisionId,
            name: forkName,
            workflowKinds: ["converter"],
            createdAt: nowIso,
            modifiedAt: nowIso,
            entryDocumentId: "converter",
            documents: [
              {
                documentId: "converter",
                kind: "converter",
                schemaVersion: 1,
                path: "documents/converter.json",
              },
            ],
            resources: [],
            thumbnail: null,
            requiredCapabilities: [],
            degradedFields: [],
            warnings: [],
          },
          project: {
            projectId: copyId,
            revisionId: forkRevisionId,
            name: forkName,
            workflowKinds: ["converter"],
            entryDocumentId: "converter",
            sourceProjectId: originalProjectId,
            sourceRevisionId: current.revisionId,
            documentIds: ["converter"],
            resourceRefs: [],
          },
          documents: forkedDocs,
          assets: {},
          thumbnail: null,
        };

    return {
      originalProjectId,
      originalSnapshot,
      forkedSnapshot,
    };
  },
  reopenPreservedProject: (projectId) => {
    const preserved = get().preservedSnapshots[projectId] ?? null;
    if (!preserved) return null;
    const meta = get().preservedMeta[projectId] ?? null;
    const restored = cloneProjectSnapshot(preserved);
    const restoredDirty = meta ? meta.dirty : false;
    const restoredSavedRevisionId = meta ? meta.savedRevisionId : restored.manifest.revisionId;
    meta?.restoreWorkflow?.();
    get().activate(restored, {
      savedRevisionId: restoredSavedRevisionId,
      dirty: restoredDirty,
    });
    if (meta) {
      set({
        documentVersions: { ...meta.documentVersions },
        savedDocumentVersions: meta.savedDocumentVersions
          ? { ...meta.savedDocumentVersions }
          : null,
        dirty: restoredDirty,
        savedRevisionId: restoredSavedRevisionId,
      });
    }
    return restored;
  },
  markSaved: (revisionId) => {
    set((state) => ({
      savedRevisionId: revisionId,
      dirty: state.revisionId !== revisionId,
      status: "idle",
      lastError: null,
      ...(state.revisionId === revisionId ? { savedDocumentVersions: { ...state.documentVersions } } : {}),
    }));
  },
  markDirty: (revisionId) => set((state) => ({
    revisionId,
    dirty: true,
    changeSequence: state.changeSequence + 1,
    documentVersions: { ...state.documentVersions, other: revisionId },
  })),
  setDocumentBaseline: (documentVersions) => set(state => ({
    documentVersions,
    savedDocumentVersions: state.dirty ? null : { ...documentVersions },
  })),
  markDocumentChanged: (kind, version, revisionId) => set(state => {
    const documentVersions = { ...state.documentVersions, [kind]: version };
    const saved = state.savedDocumentVersions;
    const dirty = !saved || !sameVersions(documentVersions, saved);
    return { documentVersions, dirty, revisionId, changeSequence: state.changeSequence + 1 };
  }),
  commitSavedSnapshot: (snapshot, expectedChangeSequence, point) => {
    const current = get();
    if (current.activeProjectId !== null && current.activeProjectId !== snapshot.manifest.projectId) return false;
    const saved = savedState(current, snapshot, expectedChangeSequence, point);
    if (!saved) return false;
    set(saved);
    return true;
  },
  commitSavedFork: (snapshot, expectedChangeSequence, expectedProjectId, point) => {
    const current = get();
    if (
      current.activeProjectId !== expectedProjectId ||
      (expectedProjectId !== null &&
        snapshot.project.sourceProjectId !== expectedProjectId)
    ) {
      return false;
    }
    const saved = savedState(current, snapshot, expectedChangeSequence, point);
    if (!saved) return false;
    set(saved);
    return true;
  },
  setRecoveryRevision: (recoveryRevisionId) => set({ recoveryRevisionId }),
  setStatus: (status, lastError = null) => set({ status, lastError }),
  beginRuntimeEpoch: () => {
    const next = get().runtimeEpoch + 1;
    set({ runtimeEpoch: next });
    return next;
  },
  reset: () => set({
    ...INITIAL_STATE,
    changeSequence: get().changeSequence + 1,
    runtimeEpoch: get().runtimeEpoch + 1,
  }),
}));
