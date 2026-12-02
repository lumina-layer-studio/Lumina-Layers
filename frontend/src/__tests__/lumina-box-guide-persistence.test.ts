import { IDBFactory, IDBObjectStore } from "fake-indexeddb";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { restoreGuideCheckpoint, writeGuideCheckpoint, type GuideSession, type PendingCapture } from "../api/luminaBoxGuidePersistence";

const key = "lumina-box-guide-checkpoint-v2";
const v1Run = "lumina-box-guide-session-v1";
const v1Pending = "lumina-box-guide-pending-v1";
const step = { datasetId: "W2", name: "White", patchIndex: 0, thickness: 0.08,
  target: { sample_role: "coated", material_symbol: "W", backing: "K" } } as const;
const run = (captureId: string): GuideSession => ({ captureId, steps: [step], index: 0, captureMode: "manual", autoGenerate: false });
async function rawRecord() {
  return new Promise<string>((resolve, reject) => {
    const open = indexedDB.open("lumina-box-guide-checkpoint");
    open.onerror = () => reject(open.error);
    open.onsuccess = () => {
      const db = open.result;
      const request = db.transaction("checkpoints").objectStore("checkpoints").get("current");
      request.onsuccess = () => { db.close(); resolve(JSON.stringify(request.result)); };
    };
  });
}
const storage = { session: null, pending: null };
const frozen: PendingCapture = { datasetId: "W2", expectedSelectedRecordId: null, request: { ...step.target, overlay_mm: step.thickness,
  capture_id: "tab-B", measurement: { protocol: "lumina-box", version: 2, type: "measurement", mode: "reflect",
    measurement_id: "d885ac5df138-12345678-307", thickness_mm: 0.08, thickness_schedule_id: "backed_gradient_7/v1",
    reflectance_xyz: [75, 76, 77] } } };

beforeEach(() => { localStorage.clear(); vi.stubGlobal("indexedDB", new IDBFactory()); });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it("commits exactly one of two same-revision writes and returns the durable winner", async () => {
  const owned = (await writeGuideCheckpoint(await restoreGuideCheckpoint(), { session: run("tab-B"), pending: null }))!;
  const [freeze, end] = await Promise.all([
    writeGuideCheckpoint(owned, { session: run("tab-B"), pending: frozen }), writeGuideCheckpoint(owned, storage),
  ]);
  expect([freeze, end].filter(Boolean)).toHaveLength(1);
  expect(await rawRecord()).toBe(JSON.stringify(freeze ?? end));
  expect(await restoreGuideCheckpoint()).toEqual(freeze ?? end);
});

it("keeps the raw stored record intact after a stale owner or revision tries to clear or write", async () => {
  const tabA = (await writeGuideCheckpoint(await restoreGuideCheckpoint(), { session: run("tab-A"), pending: null }))!;
  const empty = (await writeGuideCheckpoint(await restoreGuideCheckpoint(), storage))!;
  const tabB = (await writeGuideCheckpoint(empty, { session: run("tab-B"), pending: null }))!;
  const pending = (await writeGuideCheckpoint(tabB, { session: run("tab-B"), pending: frozen }))!;
  const bytes = await rawRecord();
  expect(pending).toMatchObject({ ownerCaptureId: "tab-B", revision: 4, updatedAt: expect.any(Number) });
  const put = vi.spyOn(IDBObjectStore.prototype, "put");
  expect(await writeGuideCheckpoint(tabA, storage)).toBeNull();
  expect(await writeGuideCheckpoint(tabA, { session: run("tab-A"), pending: null })).toBeNull();
  expect(await writeGuideCheckpoint(tabB, { session: { ...run("tab-B"), index: 1 }, pending: null })).toBeNull();
  expect(put).not.toHaveBeenCalled();
  expect(await rawRecord()).toBe(bytes);
});

it.each(["v1", "v2"])("migrates %s once and removes only the imported bytes after commit", async version => {
  const legacy = { captureId: "tab-B", steps: [step], index: 0 };
  if (version === "v1") {
    localStorage.setItem(v1Run, JSON.stringify(legacy));
    localStorage.setItem(v1Pending, JSON.stringify(frozen));
  } else {
    localStorage.setItem(key, JSON.stringify({ session: { ...legacy, captureMode: "auto" },
      pending: frozen, ownerCaptureId: "tab-B", revision: 8, updatedAt: 13 }));
  }
  const first = await restoreGuideCheckpoint();
  expect(first).toMatchObject({ session: { captureId: "tab-B", captureMode: version === "v2" ? "auto" : "manual", autoGenerate: false },
    revision: version === "v2" ? 8 : 0, pending: frozen });
  expect([key, "lumina-box-guide-session-v1", "lumina-box-guide-pending-v1"].map(name => localStorage.getItem(name))).toEqual([null, null, null]);
  expect(await rawRecord()).toBe(JSON.stringify(first));
  const later = JSON.stringify({ session: run("old"), pending: null });
  localStorage.setItem(key, later);
  expect(await restoreGuideCheckpoint()).toEqual(first);
  expect(localStorage.getItem(key)).toBe(later);
});

it("rejects an interrupted migration and keeps the original bytes available for retry", async () => {
  const bytes = JSON.stringify({ session: run("tab-B"), pending: frozen });
  localStorage.setItem(key, bytes);
  const original = IDBObjectStore.prototype.put;
  vi.spyOn(IDBObjectStore.prototype, "put").mockImplementationOnce(function (this: IDBObjectStore, ...args) {
    const request = original.apply(this, args);
    this.transaction.abort();
    return request;
  });
  await expect(restoreGuideCheckpoint()).rejects.toThrow("box_guide_storage_failed");
  expect(localStorage.getItem(key)).toBe(bytes);
  expect((await restoreGuideCheckpoint()).pending).toEqual(frozen);
});

const reading = (owner: string, seq: number) => ({
  version: 3, ownerCaptureId: owner, revision: 2, updatedAt: 1234, session: run(owner),
  pending: { ...frozen, request: { ...frozen.request, capture_id: owner,
    measurement: { ...frozen.request.measurement!, measurement_id: `d885ac5df138-12345678-${seq}` } } },
});

it("recovers a late legacy frame in an idle database before a stale clear can claim the old revision", async () => {
  const empty = await restoreGuideCheckpoint();
  const late = reading("pre-upgrade", 917);
  localStorage.setItem(key, JSON.stringify(late));
  expect(await writeGuideCheckpoint(empty, storage)).toBeNull();
  const recovered = await restoreGuideCheckpoint();
  expect(recovered).toMatchObject({ ownerCaptureId: late.ownerCaptureId, session: late.session, pending: late.pending });
  expect(recovered.revision).toBeGreaterThan(late.revision);
  expect(JSON.stringify(recovered)).toBe(await rawRecord());
  expect(localStorage.getItem(key)).toBeNull();
});

it("preserves both active frames until the native session ends, then imports the legacy frame", async () => {
  const active = (await writeGuideCheckpoint(await restoreGuideCheckpoint(), { session: run("tab-B"), pending: frozen }))!;
  const bytes = JSON.stringify(reading("legacy", 917));
  localStorage.setItem(key, bytes);
  expect(await restoreGuideCheckpoint()).toEqual(active);
  expect(localStorage.getItem(key)).toBe(bytes);
  await writeGuideCheckpoint(active, storage);
  expect(localStorage.getItem(key)).toBe(bytes);
  expect((await restoreGuideCheckpoint()).pending).toEqual(JSON.parse(bytes).pending);
});

it.each(["v2", "v1"])("keeps newer %s bytes written between snapshot and commit", async version => {
  const first = reading("legacy", 916), second = reading("legacy", 917);
  const name = version === "v2" ? key : v1Pending;
  const bytes = (record: typeof first) => JSON.stringify(version === "v2" ? record : record.pending);
  if (version === "v1") localStorage.setItem(v1Run, JSON.stringify(first.session));
  localStorage.setItem(name, bytes(first));
  const original = IDBObjectStore.prototype.put;
  vi.spyOn(IDBObjectStore.prototype, "put").mockImplementationOnce(function (this: IDBObjectStore, ...args) {
    localStorage.setItem(name, bytes(second));
    return original.apply(this, args);
  });
  const migrated = await restoreGuideCheckpoint();
  expect(migrated.pending).toEqual(first.pending);
  expect(localStorage.getItem(name)).toBe(bytes(second));
  if (version === "v1") expect(localStorage.getItem(v1Run)).toBe(JSON.stringify(second.session));
  expect(await restoreGuideCheckpoint()).toEqual(migrated);
  await writeGuideCheckpoint(migrated, storage);
  expect(await restoreGuideCheckpoint()).toMatchObject({ session: second.session, pending: second.pending });
});

it("migrates a combined checkpoint without deleting a different pending frame from v1", async () => {
  const combined = reading("combined", 917), split = reading("split", 918);
  localStorage.setItem(key, JSON.stringify(combined));
  localStorage.setItem(v1Run, JSON.stringify(split.session));
  localStorage.setItem(v1Pending, JSON.stringify(split.pending));
  const first = await restoreGuideCheckpoint();
  expect(first.pending).toEqual(combined.pending);
  expect(localStorage.getItem(key)).toBeNull();
  expect(localStorage.getItem(v1Pending)).toBe(JSON.stringify(split.pending));
  expect(localStorage.getItem(v1Run)).toBe(JSON.stringify(split.session));
  await writeGuideCheckpoint(first, storage);
  expect((await restoreGuideCheckpoint()).pending).toEqual(split.pending);
});

it("recovers an orphan v1 frame even alongside an old empty combined checkpoint", async () => {
  const previous = { ownerCaptureId: null, revision: 5, updatedAt: 18, ...storage };
  localStorage.setItem(key, JSON.stringify(previous));
  const split = reading("orphan", 917);
  localStorage.setItem(v1Pending, JSON.stringify(split.pending));
  const recovered = await restoreGuideCheckpoint();
  expect(recovered).toMatchObject({ session: { captureId: "orphan", recoveryOnly: true }, pending: split.pending });
  expect(localStorage.getItem(v1Pending)).toBeNull();
  expect(localStorage.getItem(key)).toBe(JSON.stringify(previous));
});

it.each(["absent", "denied", "open-error", "blocked-upgrade"])("restores read-only and rejects every write when IndexedDB is %s", async reason => {
  const native = indexedDB;
  const bytes = JSON.stringify(reading("legacy", 917));
  localStorage.setItem(key, bytes);
  if (reason === "absent") vi.stubGlobal("indexedDB", undefined);
  if (reason === "denied") vi.stubGlobal("indexedDB", { open() { throw new DOMException("Disabled", "SecurityError"); } });
  if (reason === "open-error" || reason === "blocked-upgrade") vi.stubGlobal("indexedDB", { open() {
    const request = { onerror: () => {}, onblocked: () => {}, error: new DOMException("Failure", "UnknownError") };
    queueMicrotask(() => reason === "blocked-upgrade" ? request.onblocked() : request.onerror());
    return request;
  } });
  const expected = await restoreGuideCheckpoint();
  expect(expected.pending).toEqual(JSON.parse(bytes).pending);
  const outcomes = await Promise.allSettled([writeGuideCheckpoint(expected, storage),
    writeGuideCheckpoint(expected, { session: run("new"), pending: null }), writeGuideCheckpoint(expected, { session: run("tab-B"), pending: frozen })]);
  for (const outcome of outcomes) expect(outcome).toMatchObject({ status: "rejected", reason: new Error("box_guide_storage_failed") });
  expect(localStorage.getItem(key)).toBe(bytes);
  vi.stubGlobal("indexedDB", native);
  expect((await restoreGuideCheckpoint()).pending).toEqual(expected.pending);
  expect(localStorage.getItem(key)).toBeNull();
});
