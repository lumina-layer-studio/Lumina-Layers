import { BACKED_GRADIENT_THICKNESSES, loadBackedGradientDataset, saveBackedGradientCapture, selectBackedGradientCapture, type BackedGradientCaptureRequest } from "./luminaBoxBackedGradient";
import { boxGuideCardKey, isBoxGuideStepCurrent, type BoxGuideStep } from "./luminaBoxGuidePlan";
import type { BoxXYZ } from "./luminaBoxMotion";
import { parseLuminaBoxFrame } from "./luminaBoxSerial";
import { backedGradientSlotKey } from "../utils/luminaBoxBackedGradientCapture";

export interface GuideSession {
  captureId: string;
  steps: BoxGuideStep[];
  index: number;
  captureMode?: "auto" | "manual";
  autoGenerate?: boolean;
  lastCard?: string;
  lastReflection?: BoxXYZ;
  recoveryOnly?: boolean;
  datasetIds?: string[];
}
export interface PendingCapture {
  datasetId: string;
  request: BackedGradientCaptureRequest;
  expectedSelectedRecordId?: string | null;
}
interface CheckpointContents { session: GuideSession | null; pending: PendingCapture | null }
export interface GuideCheckpoint extends CheckpointContents {
  ownerCaptureId: string | null;
  revision: number;
  updatedAt: number;
}
const legacyCheckpointKey = "lumina-box-guide-checkpoint-v2";
const legacySessionKey = "lumina-box-guide-session-v1";
const legacyPendingKey = "lumina-box-guide-pending-v1";
const validId = (value: unknown) => typeof value === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(value);
function validRun(run: GuideSession | null): run is GuideSession {
  return !!run && validId(run.captureId) && Number.isInteger(run.index) && Array.isArray(run.steps)
    && run.index >= 0 && run.index <= run.steps.length && run.steps.length > 0 && run.steps.length <= 32
    && run.steps.every(s => s?.target && typeof s.datasetId === "string" && typeof s.name === "string"
      && Number.isInteger(s.patchIndex) && Number.isFinite(s.thickness))
    && (!run.lastReflection || Array.isArray(run.lastReflection) && run.lastReflection.length === 3
      && run.lastReflection.every(v => Number.isFinite(v) && v >= 0))
    && (run.datasetIds === undefined || Array.isArray(run.datasetIds) && run.datasetIds.every(validId));
}
function validPending(value: PendingCapture | null): value is PendingCapture {
  return !!value?.request?.measurement && validId(value.request.capture_id) && typeof value.datasetId === "string"
    && parseLuminaBoxFrame(JSON.stringify(value.request.measurement)).kind === "measurement";
}
function recoverSingle({ datasetId, request }: PendingCapture): GuideSession {
  const { sample_role, material_symbol, backing } = request;
  const patchIndex = BACKED_GRADIENT_THICKNESSES.findIndex(v => v === request.overlay_mm);
  return { captureId: request.capture_id, index: 0, recoveryOnly: true,
    steps: [{ datasetId, name: request.sample_name || "", target: { sample_role, material_symbol, backing }, thickness: request.overlay_mm, patchIndex }] };
}
interface LegacyEntry { name: string; raw: string | null }
function readLegacy<T>(name: string) {
  let raw: string | null = null;
  try {
    raw = localStorage.getItem(name);
    return { name, raw, value: JSON.parse(raw ?? "null") as T | null };
  } catch { return { name, raw, value: null }; }
}

function legacySnapshot() {
  const combined = readLegacy<GuideCheckpoint>(legacyCheckpointKey);
  const splitRun = readLegacy<GuideSession>(legacySessionKey);
  const splitPending = readLegacy<PendingCapture>(legacyPendingKey);
  const v2 = combined.value;
  const useCombined = v2 && (validPending(v2.pending) || (!validPending(splitPending.value)
    && (validRun(v2.session) || (v2.session === null && v2.pending === null))));
  const run = useCombined ? v2.session : splitRun.value;
  const pending = useCombined ? v2.pending : splitPending.value;
  const frozen = validPending(pending) ? pending : null;
  const matchingRun = validRun(run) && (!frozen || run.captureId === frozen.request.capture_id) ? run : null;
  const session = matchingRun ?? (frozen ? recoverSingle(frozen) : null);
  const checkpoint: GuideCheckpoint = {
    session: session ? { ...session, captureMode: session.captureMode === "auto" ? "auto" : "manual",
      autoGenerate: session.autoGenerate === true } : null,
    pending: frozen, ownerCaptureId: session?.captureId ?? null,
    revision: useCombined && Number.isSafeInteger(v2.revision) ? v2.revision : 0,
    updatedAt: useCombined && Number.isFinite(v2.updatedAt) ? v2.updatedAt : 0,
  };
  const entries: LegacyEntry[] = [];
  if (useCombined) entries.push(combined);
  else {
    if (matchingRun) entries.push(splitRun);
    if (frozen) entries.push(splitPending);
  }
  return { checkpoint, entries };
}

function stillPresent({ name, raw }: LegacyEntry) {
  try { return raw !== null && localStorage.getItem(name) === raw; } catch { return false; }
}

const databaseName = "lumina-box-guide-checkpoint";
const storeName = "checkpoints";
type Change = (current: GuideCheckpoint) => GuideCheckpoint | null;

async function openCheckpointDatabase(): Promise<IDBDatabase | undefined> {
  try {
    if (!globalThis.indexedDB) return undefined;
    return await new Promise<IDBDatabase | undefined>((resolve) => {
      const request = indexedDB.open(databaseName, 1);
      request.onupgradeneeded = () => request.result.createObjectStore(storeName);
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => resolve(undefined);
      request.onblocked = () => {
        request.onsuccess = () => request.result.close();
        resolve(undefined);
      };
    });
  } catch { return undefined; }
}

async function transactCheckpoint(change?: Change, signal?: AbortSignal): Promise<GuideCheckpoint | null> {
  signal?.throwIfAborted();
  const legacy = legacySnapshot();
  const db = await openCheckpointDatabase();
  if (!db) {
    signal?.throwIfAborted();
    if (change) throw new Error("box_guide_storage_failed");
    return legacy.checkpoint;
  }
  try {
    signal?.throwIfAborted();
    return await new Promise<GuideCheckpoint | null>((resolve, reject) => {
      const tx = db.transaction(storeName, "readwrite", { durability: "strict" });
      const store = tx.objectStore(storeName);
      const request = store.get("current");
      let result: GuideCheckpoint | null = null;
      let migrated: LegacyEntry[] = [];
      let failure: unknown;
      const abort = () => {
        try { tx.abort(); } catch { /* The transaction has already committed. */ }
      };
      signal?.addEventListener("abort", abort, { once: true });
      tx.onabort = () => {
        signal?.removeEventListener("abort", abort);
        reject(signal?.reason ?? new Error("box_guide_storage_failed", { cause: failure ?? tx.error }));
      };
      tx.oncomplete = () => {
        signal?.removeEventListener("abort", abort);
        // Keep a split record together if either part changed during the transaction.
        if (migrated.every(stillPresent)) {
          for (const entry of migrated) {
            try { if (stillPresent(entry)) localStorage.removeItem(entry.name); } catch { /* Keep the legacy copy. */ }
          }
        }
        resolve(result);
      };
      request.onsuccess = () => {
        try {
          const stored: GuideCheckpoint | undefined = request.result;
          const importPending = stored?.session === null && stored.pending === null
            && legacy.checkpoint.pending && legacy.entries.every(stillPresent);
          const current = importPending ? { ...legacy.checkpoint,
            revision: Math.max(stored.revision, legacy.checkpoint.revision) + 1, updatedAt: Date.now() } : stored ?? legacy.checkpoint;
          result = change ? change(current) : current;
          if (!stored || importPending) {
            store.put(result ?? current, "current");
            migrated = legacy.entries;
          } else if (change && result) store.put(result, "current");
        } catch (error) { failure = error; abort(); }
      };
    });
  } finally { db.close(); }
}

export async function restoreGuideCheckpoint(signal?: AbortSignal): Promise<GuideCheckpoint> {
  // A read always returns the stored or freshly migrated checkpoint.
  return (await transactCheckpoint(undefined, signal))!;
}

export function writeGuideCheckpoint(expected: GuideCheckpoint, value: CheckpointContents, signal?: AbortSignal) {
  return transactCheckpoint(current => {
    if (current.ownerCaptureId !== expected.ownerCaptureId || current.revision !== expected.revision) return null;
    return { ...value, ownerCaptureId: value.session?.captureId ?? null, revision: current.revision + 1, updatedAt: Date.now() };
  }, signal);
}

export type ConflictChoice = "keep" | "recovered";
export interface CaptureConflict { recoveredId: string; selectedId: string | null }

export async function reconcileCapture(run: GuideSession, frozen: PendingCapture, signal: AbortSignal, choice?: ConflictChoice) {
  const { datasetId, request } = frozen;
  const slot = backedGradientSlotKey(request, request.overlay_mm);
  const index = run.steps.findIndex(step => step.datasetId === datasetId && backedGradientSlotKey(step.target, step.thickness) === slot);
  if (request.capture_id !== run.captureId || index < 0 || (index !== run.index && index !== run.index - 1)) throw new Error("box_guide_invalid_target");
  const step = run.steps[index];
  let dataset = await loadBackedGradientDataset(datasetId);
  signal.throwIfAborted();
  if (!isBoxGuideStepCurrent(step, dataset)) throw new Error("box_guide_invalid_target");
  let record = dataset.captures.find(item => item.capture_id === run.captureId && item.measurement_id === request.measurement?.measurement_id);
  const expected = frozen.expectedSelectedRecordId ?? null;
  const previous = dataset.selected_capture_ids[slot] ?? null;
  let conflict = previous !== expected && previous !== record?.record_id;
  if (!record) {
    const response = await saveBackedGradientCapture(datasetId, { ...request, check_selected_record: true, expected_selected_record_id: expected });
    signal.throwIfAborted();
    dataset = response.dataset;
    record = response.record;
    conflict = response.selection_conflict ?? (dataset.selected_capture_ids[slot] !== record.record_id);
  }
  const selectedId = dataset.selected_capture_ids[slot] ?? null;
  if (conflict || selectedId !== record.record_id) {
    if (!choice || (choice === "keep" && !selectedId)) {
      return { dataset, session: run, conflict: { recoveredId: record.record_id, selectedId } };
    }
    if (choice === "recovered") {
      dataset = await selectBackedGradientCapture(datasetId, record.record_id);
      signal.throwIfAborted();
      if (dataset.selected_capture_ids[slot] !== record.record_id) throw new Error("box_guide_selection_changed");
    }
  }
  const selected = dataset.captures.find(item => item.record_id === dataset.selected_capture_ids[slot]);
  const measurement = selectedId !== record.record_id && choice === "keep" ? selected?.device_measurement : request.measurement;
  return { dataset, conflict: null, session: { ...run, index: index + 1, lastCard: boxGuideCardKey(step),
    lastReflection: measurement && measurement.mode !== "transmit" ? measurement.reflectance_xyz : undefined } };
}
