import { IDBFactory } from "fake-indexeddb";
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { finishGuideProfiles } from "../api/luminaBoxGuideFit";
import * as guidePersistence from "../api/luminaBoxGuidePersistence";
import { restoreGuideCheckpoint } from "../api/luminaBoxGuidePersistence";
import { BoxGuideReader } from "../api/luminaBoxGuided";
import { buildBoxGuideSteps, isBoxGuideStepCurrent } from "../api/luminaBoxGuidePlan";
import { listBackedGradientDatasets, loadBackedGradientDataset, saveBackedGradientCapture, selectBackedGradientCapture } from "../api/luminaBoxBackedGradient";
import type { LuminaBoxMaterialDataset } from "../api/luminaBoxMaterials";
import type { LuminaBoxMeasurement } from "../api/luminaBoxSerial";
import type { PanelFrame } from "../api/luminaBoxPanel";
import { createLuminaBoxSerialStore } from "../stores/luminaBoxSerialStore";
import { useLuminaBoxGuidedSerialStore } from "../stores/luminaBoxGuidedSerialStore";
import { useLuminaBoxGuided } from "../hooks/useLuminaBoxGuided";

vi.mock("../api/luminaBoxGuideFit", () => ({ finishGuideProfiles: vi.fn() }));
vi.mock("../api/luminaBoxBackedGradient", async (original) => ({
  ...await original<typeof import("../api/luminaBoxBackedGradient")>(),
  listBackedGradientDatasets: vi.fn(), loadBackedGradientDataset: vi.fn(), saveBackedGradientCapture: vi.fn(), selectBackedGradientCapture: vi.fn(),
}));

const boot = "d885ac5df138-12345678";
const panel: PanelFrame = { id: 1, boot, rev: 1, loc: 0x101, busy: false, cal: 7, result: "view", pixels: "00".repeat(1024) };
function measurement(sequence: number, xyz = [0, 0, 0], thickness = 0.08): LuminaBoxMeasurement {
  return { protocol: "lumina-box", version: 2, type: "measurement", measurement_id: `${boot}-${sequence}`,
    mode: "reflect", thickness_mm: thickness, thickness_schedule_id: "backed_gradient_7/v1", reflectance_xyz: xyz as [number, number, number] };
}
function backing(role: "W" | "K"): LuminaBoxMaterialDataset {
  const other = role === "W" ? "K" : "W";
  return { schema_version: "1.0", kind: "lumina_box_backed_gradient", dataset_id: `dataset-${role}`, name: `${role} PLA`,
    brand: "", material_type: "PLA", batch: "", notes: "", materials: { W: "W PLA", K: "K PLA" },
    created_at: "2026-11-08T00:00:00Z", updated_at: "2026-11-08T00:00:00Z", revision: 0,
    total_mm: 3, observation_face: "bed_contact", thicknesses_mm: [0.08, 0.16, 0.24, 0.32, 0.64, 1.28, 2],
    captures: [], selected_capture_ids: {}, workflow: { kind: "backing_material", material_symbol: role,
      backing_material_id: `material-${role}`, opposite_material_id: `material-${other}` } };
}

beforeEach(() => { localStorage.clear(); vi.stubGlobal("indexedDB", new IDBFactory()); vi.clearAllMocks(); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers(); });

describe("guided capture planning and stable readings", () => {
  it("orders both physical strips and their own 3 mm references without mixing identities", () => {
    const white = backing("W"), black = backing("K");
    const steps = buildBoxGuideSteps([white, black], true);
    expect(steps).toHaveLength(16);
    expect(steps.slice(0, 7).map((item) => [item.target.material_symbol, item.target.backing, item.thickness]))
      .toEqual([0.08, 0.16, 0.24, 0.32, 0.64, 1.28, 2].map((value) => ["W", "K", value]));
    expect(steps[7]).toMatchObject({ target: { material_symbol: "W", backing: "W", sample_role: "bare_backing" }, thickness: 0, patchIndex: -1 });
    expect(steps[8]).toMatchObject({ datasetId: black.dataset_id, target: { material_symbol: "K", backing: "W" }, thickness: 0.08 });
    expect(steps[15].target).toEqual({ material_symbol: "K", backing: "K", sample_role: "bare_backing" });
    expect(isBoxGuideStepCurrent(steps[0], black)).toBe(false);
  });

  it("resumes only missing slots and includes both backings for an ordinary color", () => {
    const white = backing("W");
    white.selected_capture_ids = { "W:K:0.08": "previous", "bare:W": "white-reference" };
    expect(buildBoxGuideSteps([white], false).map((item) => item.thickness)).toEqual([0.16, 0.24, 0.32, 0.64, 1.28, 2]);
    const red: LuminaBoxMaterialDataset = { ...white, workflow: { kind: "material", material_symbol: "R", reference_id: "ref" }, selected_capture_ids: {} };
    const steps = buildBoxGuideSteps([red], false);
    expect(steps).toHaveLength(14);
    expect(steps.slice(0, 7).every((item) => item.target.backing === "K")).toBe(true);
    expect(steps.slice(7).every((item) => item.target.backing === "W")).toBe(true);
  });

  it("remeasures W2 without enlisting its reference material's own capture", () => {
    const w2 = { ...backing("W"), dataset_id: "W2" };
    expect(buildBoxGuideSteps([w2], true).map(step => step.datasetId)).toEqual(Array(8).fill("W2"));
  });
});

describe("USB menu control", () => {
  it("reuses Manual L2 sampling without requesting a formal measurement or touching calibration", async () => {
    vi.useFakeTimers();
    const store = createLuminaBoxSerialStore(() => null, { panelOnly: true });
    let location = 0x104, revision = 1, lamp = false;
    const send = vi.fn((command) => {
      if (command.type === "key") {
        if (command.key === "up") location--;
        else if (command.key === "down") location++;
        else if (command.key === "ok" && location === 0x103) location = 0xc00;
        else if (command.key === "ok" && location === 0xc01) lamp = true;
        revision++;
      }
      queueMicrotask(() => store.setState({ panelFrame: { ...panel, cal: 0, id: command.id, rev: revision, loc: location,
        result: command.type === "key" ? "pressed" : "view", receivedAt: Date.now(), live_supported: true,
        live: lamp ? { seq: 1, at: 500, ready: false, lights: "reflect", xyz: [1, 2, 3], lux: 1, reflectance_xyz: null } : undefined } }));
      return true;
    });
    store.setState({ status: "connected", sendPanel: send });
    const result = new BoxGuideReader(store).startLive(new AbortController().signal);
    const check = expect(result).resolves.toBe(true);
    await vi.runAllTimersAsync(); await check;
    expect(send.mock.calls.filter(([command]) => command.type === "key").map(([command]) => command.key)).toEqual(["up", "ok", "down", "ok"]);
    expect(store.getState().lastMeasurement).toBeNull();
  });

  it("keeps older panel firmware usable without trying to control its sampling", async () => {
    const store = createLuminaBoxSerialStore(() => null, { panelOnly: true });
    const send = vi.fn((command) => {
      queueMicrotask(() => store.setState({ panelFrame: { ...panel, id: command.id, receivedAt: Date.now() } })); return true;
    });
    store.setState({ status: "connected", sendPanel: send });
    await expect(new BoxGuideReader(store).startLive(new AbortController().signal)).resolves.toBe(false);
    expect(send.mock.calls.every(([command]) => command.type === "view")).toBe(true);
  });

  it("continues measuring when the firmware opens its message overlay after a result", async () => {
    vi.useFakeTimers();
    const store = createLuminaBoxSerialStore(() => null, { panelOnly: true });
    let location = 0x0d00;
    let revision = 1;
    let sequence = 0;
    const send = vi.fn((command) => {
      let completed: LuminaBoxMeasurement | null = null;
      if (command.type === "key") {
        if (command.key === "back") location = 0x101;
        else if (command.key === "ok" && location === 0x101) location = 0x200;
        else if (command.key === "down") location++;
        else if (command.key === "up") location--;
        else if (command.key === "ok" && location === 0x202) {
          completed = measurement(++sequence, [1, 2, 3], 0.24);
          location = 0x0d00;
        }
        revision++;
      }
      const reply = { ...panel, id: command.id, loc: location, rev: revision,
        result: command.type === "key" ? "pressed" as const : "view" as const, receivedAt: Date.now() };
      queueMicrotask(() => store.setState({ panelFrame: reply }));
      if (completed) setTimeout(() => store.setState({ lastMeasurement: completed }), 220);
      return true;
    });
    store.setState({ status: "connected", sendPanel: send });
    const reader = new BoxGuideReader(store);
    const result = (async () => [await reader.measure(2, new AbortController().signal), await reader.measure(2, new AbortController().signal)])();
    const verification = expect(result).resolves.toEqual([measurement(1, [1, 2, 3], 0.24), measurement(2, [1, 2, 3], 0.24)]);
    await vi.runAllTimersAsync();
    await verification;
    expect(send.mock.calls.filter(([command]) => command.type === "key" && command.key === "back")).toHaveLength(2);
  });

  it("rejects a stale key acknowledgement before triggering a measurement", async () => {
    const store = createLuminaBoxSerialStore(() => null, { panelOnly: true });
    const send = vi.fn((command) => {
      queueMicrotask(() => store.setState({ panelFrame: { ...panel, id: command.id,
        result: command.type === "view" ? "view" : "stale", receivedAt: Date.now() } }));
      return true;
    });
    store.setState({ status: "connected", sendPanel: send });
    await expect(new BoxGuideReader(store).measure(0, new AbortController().signal)).rejects.toThrow("box_guide_controls_changed");
    expect(send.mock.calls.filter(([command]) => command.type === "key")).toHaveLength(1);
  });

  it("observes only native frames from the current verified panel boot without issuing capture ACKs", async () => {
    let input!: ReadableStreamDefaultController<Uint8Array>;
    const writes = vi.fn();
    const port = { readable: new ReadableStream<Uint8Array>({ start(controller) { input = controller; } }),
      writable: new WritableStream<Uint8Array>({ write: writes }), open: vi.fn(async () => {}), close: vi.fn(async () => {}) };
    const store = createLuminaBoxSerialStore(() => ({ requestPort: async () => port }), { panelOnly: true, panelMeasurements: true });
    store.getState().connectPanel();
    const flush = async () => { for (let i = 0; i < 12; i++) await Promise.resolve(); };
    const push = async (data: unknown) => { input.enqueue(new TextEncoder().encode(JSON.stringify(data) + "\n")); await flush(); };
    await flush();
    await push(measurement(1));
    expect(store.getState().lastMeasurement).toBeNull();
    await push({ protocol: "lumina-box-panel", version: 1, type: "frame", ...panel });
    await push(measurement(2));
    expect(store.getState().lastMeasurement?.measurement_id).toBe(`${boot}-2`);
    await push({ ...measurement(3), measurement_id: "000000000000-deadbeef-3" });
    expect(store.getState().lastMeasurement?.measurement_id).toBe(`${boot}-2`);
    expect(writes).not.toHaveBeenCalled();
    await store.getState().disconnect();
  });
});

describe("hands-free capture saves", () => {
  let dataset: LuminaBoxMaterialDataset;
  let sequence: number;
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
    dataset = backing("W");
    for (const thickness of [0.16, 0.24, 0.32, 0.64, 1.28, 2]) dataset.selected_capture_ids[`W:K:${thickness.toFixed(2)}`] = `previous-${thickness}`;
    dataset.selected_capture_ids["bare:W"] = "reference";
    sequence = 0;
    vi.mocked(listBackedGradientDatasets).mockImplementation(async () => [dataset]);
    vi.mocked(loadBackedGradientDataset).mockImplementation(async () => dataset);
    vi.spyOn(BoxGuideReader.prototype, "view").mockResolvedValue(panel);
    vi.spyOn(BoxGuideReader.prototype, "startLive").mockResolvedValue(true);
    vi.spyOn(BoxGuideReader.prototype, "measure").mockImplementation(async () => measurement(++sequence, [12, 13, 14]));
    useLuminaBoxGuidedSerialStore.setState({ status: "connected", issue: null, lastMeasurement: null,
      panelFrame: { ...panel, receivedAt: Date.now(), live_supported: true },
      trace: [{ at: Date.now() - 10_000, event: "connect_started" }] });
    vi.mocked(saveBackedGradientCapture).mockReset().mockImplementation(async (id, request) => {
      const slot = `W:K:${request.overlay_mm.toFixed(2)}`;
      const record = { record_id: request.measurement!.measurement_id, dataset_id: id, capture_id: request.capture_id,
        measurement_id: request.measurement!.measurement_id, created_at: request.received_at!, received_at: request.received_at!,
        material_symbol: request.material_symbol, backing: request.backing, sample_role: request.sample_role,
        overlay_mm: request.overlay_mm, backing_mm: 3 - request.overlay_mm, total_mm: 3 as const,
        reflectance_percent_xyz: request.measurement!.mode === "reflect" ? request.measurement!.reflectance_xyz : [0, 0, 0] as [number, number, number],
        device_measurement: request.measurement!, source: "device" as const, sample_name: "", notes: "", capture_context: {}, selected: true };
      dataset = { ...dataset, revision: dataset.revision + 1, captures: [...dataset.captures, record],
        selected_capture_ids: { ...dataset.selected_capture_ids, [slot]: record.record_id } };
      return { record, dataset, deduplicated: false };
    });
  });

  async function waitForGuide(check: () => void) {
    await vi.waitFor(async () => {
      await act(async () => { await vi.advanceTimersByTimeAsync(10); });
      check();
    }, { interval: 10 });
  }

  async function mount() {
    const hook = renderHook(() => useLuminaBoxGuided());
    await waitForGuide(() => expect(hook.result.current.checkpointStatus).toBe("ready"));
    if (!hook.result.current.session) act(() => { hook.result.current.setGenerate(false); });
    return hook;
  }

  let liveSequence = 0;
  async function feed(count: number, values: [number, number, number] = [12, 13, 14]) {
    for (let index = 0; index < count; index++) {
      await act(async () => { await vi.advanceTimersByTimeAsync(500); });
      act(() => useLuminaBoxGuidedSerialStore.setState({ panelFrame: { ...panel, live_supported: true, receivedAt: Date.now(),
        live: { seq: ++liveSequence, at: liveSequence * 500, ready: true, lights: "reflect", xyz: values, lux: 10, reflectance_xyz: values } } }));
      await act(async () => { await vi.advanceTimersByTimeAsync(100); });
    }
  }

  it("holds USB, dataset creation and checkpoint writes until the saved session is hydrated", async () => {
    const saved = await restoreGuideCheckpoint();
    const session = { captureId: "recover", steps: buildBoxGuideSteps([dataset], false), index: 0, captureMode: "manual" as const, autoGenerate: false };
    let deliver!: (value: typeof saved) => void;
    vi.spyOn(guidePersistence, "restoreGuideCheckpoint").mockImplementationOnce(() => new Promise(resolve => { deliver = resolve; }));
    const write = vi.spyOn(guidePersistence, "writeGuideCheckpoint");
    const create = vi.fn(async () => ({ dataset }));
    const hook = renderHook(useLuminaBoxGuided);
    expect(hook.result.current.checkpointStatus).toBe("loading");
    await act(async () => {
      hook.result.current.startDataset(dataset);
      await hook.result.current.startCreatedDataset(create);
      hook.result.current.reset();
      hook.result.current.setGenerate(true);
      hook.result.current.resume();
    });
    expect(write).not.toHaveBeenCalled();
    expect(create).not.toHaveBeenCalled();
    expect(BoxGuideReader.prototype.startLive).not.toHaveBeenCalled();
    await act(async () => { deliver({ ...saved, session, ownerCaptureId: session.captureId }); });
    expect(hook.result.current).toMatchObject({ phase: "paused", checkpointStatus: "ready", session, captureMode: "manual", generate: false });
    expect(write).not.toHaveBeenCalled();
  });

  it("stops a capture start before measuring or opening a port when durable storage is unavailable", async () => {
    vi.stubGlobal("indexedDB", undefined);
    const choose = vi.spyOn(useLuminaBoxGuidedSerialStore.getState(), "connectPanel");
    useLuminaBoxGuidedSerialStore.setState({ status: "disconnected" });
    const hook = await mount();
    act(() => hook.result.current.startDataset(dataset));
    await waitForGuide(() => expect(hook.result.current.phase).toBe("error"));
    expect(hook.result.current.error).toBe("box_guide_storage_failed");
    expect(choose).not.toHaveBeenCalled();
    expect(BoxGuideReader.prototype.measure).not.toHaveBeenCalled();
    expect(saveBackedGradientCapture).not.toHaveBeenCalled();
    expect(localStorage.getItem("lumina-box-guide-checkpoint-v2")).toBeNull();
  });

  it("restores manual confirmation and readings-only through pause, unmount and resume", async () => {
    const first = renderHook(useLuminaBoxGuided);
    await waitForGuide(() => expect(first.result.current.checkpointStatus).toBe("ready"));
    await act(async () => { first.result.current.setCaptureMode("manual"); first.result.current.setGenerate(false); });
    act(() => first.result.current.startDataset(dataset));
    await feed(2);
    act(() => first.result.current.pause());
    await feed(1);
    expect((await restoreGuideCheckpoint()).session).toMatchObject({ captureMode: "manual", autoGenerate: false });
    first.unmount();
    useLuminaBoxGuidedSerialStore.setState({ status: "connected", panelFrame: { ...panel, receivedAt: Date.now(), live_supported: true } });
    const restored = renderHook(useLuminaBoxGuided);
    await waitForGuide(() => expect(restored.result.current.checkpointStatus).toBe("ready"));
    expect(restored.result.current).toMatchObject({ captureMode: "manual", generate: false });
    act(() => restored.result.current.resume());
    await feed(12);
    expect(saveBackedGradientCapture).not.toHaveBeenCalled();
    act(() => restored.result.current.confirmPosition());
    await feed(10);
    expect(saveBackedGradientCapture).toHaveBeenCalledOnce();
    expect(finishGuideProfiles).not.toHaveBeenCalled();
    expect(restored.result.current.phase).toBe("done");
  });

  it("saves changed preferences mid-session and defaults legacy preferences to manual and readings-only", async () => {
    localStorage.setItem("lumina-box-guide-session-v1", JSON.stringify({ captureId: "old", index: 0, steps: buildBoxGuideSteps([dataset], false) }));
    const hook = renderHook(useLuminaBoxGuided);
    await waitForGuide(() => expect(hook.result.current.checkpointStatus).toBe("ready"));
    expect(hook.result.current).toMatchObject({ phase: "paused", captureMode: "manual", generate: false });
    await act(async () => { hook.result.current.setCaptureMode("auto"); hook.result.current.setGenerate(true); });
    expect((await restoreGuideCheckpoint()).session).toMatchObject({ captureMode: "auto", autoGenerate: true, index: 0 });
  });

  it("opens manual confirmation only after the initial 6.5 second lamp warmup", async () => {
    const hook = await mount();
    const connectedAt = Date.now();
    useLuminaBoxGuidedSerialStore.setState({ trace: [{ at: connectedAt, event: "connect_started" }] });
    act(() => { hook.result.current.setCaptureMode("manual"); hook.result.current.startDataset(dataset); });
    await waitForGuide(() => expect(hook.result.current.phase).toBe("warming"));
    await act(async () => { await vi.advanceTimersByTimeAsync(connectedAt + 1000 - Date.now()); });
    expect(hook.result.current.phase).toBe("warming");
    act(() => hook.result.current.confirmPosition());
    expect(hook.result.current.manualRequested).toBe(false);
    await act(async () => { await vi.advanceTimersByTimeAsync(5500); });
    expect(hook.result.current.phase).toBe("placing");
    await feed(6);
    act(() => hook.result.current.confirmPosition());
    await feed(10);
    expect(saveBackedGradientCapture).toHaveBeenCalledOnce();
    expect(hook.result.current.phase).toBe("done");
  });

  it.each(["keep", "recovered"] as const)("preserves both readings on a selection race until the operator chooses %s", async choice => {
    const step = buildBoxGuideSteps([dataset], false)[0];
    const request = { ...step.target, capture_id: "offline", overlay_mm: step.thickness, measurement: measurement(42, [12, 13, 14]) };
    const slot = "W:K:0.08";
    const server = await saveBackedGradientCapture(dataset.dataset_id, { ...request, capture_id: "recent", measurement: measurement(43, [75, 76, 77]) });
    const newer = server.record.record_id;
    const recovered = { ...server.record, record_id: "recovered", capture_id: "offline", measurement_id: request.measurement.measurement_id, selected: false };
    vi.mocked(saveBackedGradientCapture).mockClear();
    if (choice === "keep") {
      // Both records reached disk before the earlier response was lost.
      dataset = { ...dataset, captures: [...dataset.captures, recovered] };
    } else {
      delete dataset.selected_capture_ids[slot];
      vi.mocked(saveBackedGradientCapture).mockImplementationOnce(async () => {
        dataset = { ...dataset, captures: [...dataset.captures, recovered],
          selected_capture_ids: { ...dataset.selected_capture_ids, [slot]: newer } };
        return { record: recovered, dataset, deduplicated: false, selection_conflict: true };
      });
    }
    localStorage.setItem("lumina-box-guide-checkpoint-v2", JSON.stringify({ session: { captureId: "offline", steps: [step], index: 0 },
      pending: { datasetId: dataset.dataset_id, expectedSelectedRecordId: null, request } }));
    const hook = await mount();
    act(() => hook.result.current.resume());
    await waitForGuide(() => expect(hook.result.current.phase).toBe("conflict"));
    expect(hook.result.current).toMatchObject({ phase: "conflict", hasPending: true, session: { index: 0 } });
    if (choice === "keep") expect(saveBackedGradientCapture).not.toHaveBeenCalled();
    else expect(saveBackedGradientCapture).toHaveBeenCalledWith(dataset.dataset_id,
      expect.objectContaining({ check_selected_record: true, expected_selected_record_id: null }));
    expect(dataset.captures).toHaveLength(2);
    expect(dataset.selected_capture_ids[slot]).toBe(newer);
    vi.mocked(selectBackedGradientCapture).mockImplementation(async (_id, recordId) =>
      dataset = { ...dataset, selected_capture_ids: { ...dataset.selected_capture_ids, [slot]: recordId } });
    act(() => hook.result.current.resolveConflict(choice));
    await waitForGuide(() => expect(hook.result.current.phase).toBe("done"));
    expect(hook.result.current).toMatchObject({ phase: "done", hasPending: false });
    expect(selectBackedGradientCapture).toHaveBeenCalledTimes(choice === "keep" ? 0 : 1);
    expect(dataset.selected_capture_ids[slot]).toBe(choice === "keep" ? newer : recovered.record_id);
    expect(dataset.captures).toHaveLength(2);
    expect(saveBackedGradientCapture).toHaveBeenCalledTimes(choice === "keep" ? 0 : 1);
  });

  it("freezes the selected record at capture time when remeasuring an occupied slot", async () => {
    dataset.selected_capture_ids["W:K:0.08"] = "prior-reading";
    vi.mocked(saveBackedGradientCapture).mockRejectedValueOnce(new Error("Offline"));
    const hook = await mount();
    act(() => hook.result.current.startDataset(dataset, true));
    await feed(12);
    expect((await restoreGuideCheckpoint()).pending).toMatchObject({ expectedSelectedRecordId: "prior-reading" });
    expect(saveBackedGradientCapture).toHaveBeenCalledWith(dataset.dataset_id,
      expect.objectContaining({ check_selected_record: true, expected_selected_record_id: "prior-reading" }));
    expect(hook.result.current.session?.index).toBe(0);
  });

  it("freezes the latest known selection from the previous slot's receipt", async () => {
    delete dataset.selected_capture_ids["W:K:0.16"];
    const save = vi.mocked(saveBackedGradientCapture);
    const append = save.getMockImplementation()!;
    save.mockImplementationOnce(async (id, request) => {
      const receipt = await append(id, request);
      dataset = { ...dataset, selected_capture_ids: { ...dataset.selected_capture_ids, "W:K:0.16": "new-selection" } };
      return { ...receipt, dataset };
    });
    vi.mocked(BoxGuideReader.prototype.measure).mockImplementation(async patch =>
      measurement(++sequence, patch === 0 ? [12, 13, 14] : [25, 26, 27], patch === 0 ? 0.08 : 0.16));
    const hook = await mount();
    act(() => hook.result.current.startDataset(dataset));
    await feed(12);
    await feed(12, [25, 26, 27]);
    expect(save.mock.calls.map(([, request]) => request.expected_selected_record_id)).toEqual([null, "new-selection"]);
    expect(hook.result.current.phase).toBe("done");
  });

  it("saves the missing W2 slot without touching K1 or the original white version", async () => {
    const white = backing("W");
    const black = backing("K");
    const original = { ...white, dataset_id: "W1" };
    const reference = { ...black, dataset_id: "K1" };
    dataset = { ...dataset, dataset_id: "W2" };
    vi.mocked(listBackedGradientDatasets).mockImplementation(async () => [original, reference, dataset]);
    const hook = await mount();
    act(() => hook.result.current.startDataset(dataset));
    await feed(12);
    expect(hook.result.current.phase).toBe("done");
    expect(vi.mocked(saveBackedGradientCapture).mock.calls.map(([id]) => id)).toEqual(["W2"]);
    expect(hook.result.current.completedIds).toEqual(["W2"]);
  });

  it("automatically opens native live readings without creating measurements or saving", async () => {
    const hook = await mount();
    await feed(8);
    expect(BoxGuideReader.prototype.startLive).toHaveBeenCalledOnce();
    expect(hook.result.current.phase).toBe("idle");
    expect(BoxGuideReader.prototype.measure).not.toHaveBeenCalled();
    expect(saveBackedGradientCapture).not.toHaveBeenCalled();
  });

  it("takes one native formal reading after a live plateau, saves it, then advances once", async () => {
    const hook = await mount();
    act(() => hook.result.current.startDataset(dataset));
    await feed(12);
    expect(BoxGuideReader.prototype.measure).toHaveBeenCalledTimes(1);
    expect(saveBackedGradientCapture).toHaveBeenCalledTimes(1);
    expect(vi.mocked(saveBackedGradientCapture).mock.calls[0][1]).toMatchObject({
      material_symbol: "W", backing: "K", overlay_mm: 0.08, measurement: measurement(1, [12, 13, 14]),
    });
    expect(hook.result.current.phase).toBe("done");
  });

  it("rejects a divergent formal reading even after explicit alignment", async () => {
    const hook = await mount();
    act(() => hook.result.current.setCaptureMode("manual"));
    vi.mocked(BoxGuideReader.prototype.measure).mockResolvedValue(measurement(41, [40, 10, 10]));
    act(() => hook.result.current.startDataset(dataset));
    await feed(8);
    act(() => hook.result.current.confirmPosition());
    await feed(14);
    expect(BoxGuideReader.prototype.measure).toHaveBeenCalledOnce();
    expect(saveBackedGradientCapture).not.toHaveBeenCalled();
    expect(hook.result.current.session?.index).toBe(0);
  });

  it("consumes a spike and return delivered in the same UI interval", async () => {
    const hook = await mount();
    act(() => hook.result.current.startDataset(dataset));
    await feed(4);
    act(() => {
      for (const xyz of [[90, 90, 90], [12, 13, 14]] as [number, number, number][]) {
        useLuminaBoxGuidedSerialStore.setState({ panelFrame: { ...panel, receivedAt: Date.now(), live_supported: true,
          live: { seq: ++liveSequence, at: liveSequence * 500, ready: true, lights: "reflect", xyz, lux: 10, reflectance_xyz: xyz } } });
      }
    });
    await feed(2);
    expect(BoxGuideReader.prototype.measure).not.toHaveBeenCalled();
    await feed(5);
    expect(saveBackedGradientCapture).toHaveBeenCalledOnce();
    expect(hook.result.current.outcome).toBe("readings");
  });

  it.each(["before request", "lost reply", "index advanced", "orphan"])("reconciles the legacy %s snapshot once", async (boundary) => {
    const step = buildBoxGuideSteps([dataset], false)[0];
    const captureId = "legacy-run";
    const request = { ...step.target, capture_id: captureId, measurement: measurement(21, [12,13,14]), overlay_mm: step.thickness };
    if (boundary !== "before request") await saveBackedGradientCapture(dataset.dataset_id, request);
    vi.mocked(saveBackedGradientCapture).mockClear();
    if (boundary !== "orphan") localStorage.setItem("lumina-box-guide-session-v1", JSON.stringify({
      captureId, steps: [step], index: boundary === "index advanced" ? 1 : 0,
    }));
    localStorage.setItem("lumina-box-guide-pending-v1", JSON.stringify({ datasetId: dataset.dataset_id, request }));
    const hook = await mount();
    act(() => hook.result.current.resume());
    await waitForGuide(() => expect(hook.result.current.phase).toBe("done"));
    expect(hook.result.current.hasPending).toBe(false);
    expect(saveBackedGradientCapture).toHaveBeenCalledTimes(boundary === "before request" ? 1 : 0);
    expect(dataset.captures).toHaveLength(1);
    hook.unmount();
    expect((await mount()).result.current.session).toBeNull();
  });

  it("does not connect or persist via a departed guide's retained start callback", async () => {
    const hook = await mount();
    const start = hook.result.current.startDataset;
    hook.unmount();
    const connect = vi.spyOn(useLuminaBoxGuidedSerialStore.getState(), "connectPanel");
    useLuminaBoxGuidedSerialStore.setState({ status: "disconnected" });
    start(dataset);
    expect(connect).not.toHaveBeenCalled();
    expect((await restoreGuideCheckpoint()).session).toBeNull();
  });

  it.each(["reset", "unmount"])("drops late dataset creation after %s without connecting", async boundary => {
    const hook = await mount();
    useLuminaBoxGuidedSerialStore.setState({ status: "disconnected" });
    const choose = vi.spyOn(useLuminaBoxGuidedSerialStore.getState(), "connectPanel");
    let resolve!: (value: { dataset: LuminaBoxMaterialDataset }) => void;
    const created = new Promise<{ dataset: LuminaBoxMaterialDataset }>(done => { resolve = done; });
    const task = hook.result.current.startCreatedDataset(() => created);
    if (boundary === "unmount") hook.unmount();
    else act(() => hook.result.current.reset());
    await act(async () => { resolve({ dataset }); await task; });
    expect(choose).not.toHaveBeenCalled();
    expect((await restoreGuideCheckpoint()).session).toBeNull();
  });

  it("stops on changing readings without saving or advancing the physical step", async () => {
    const hook = await mount();
    vi.mocked(BoxGuideReader.prototype.measure).mockImplementation(async () => measurement(++sequence, [40, 10, 10]));
    act(() => hook.result.current.startDataset(dataset));
    await feed(32);
    expect(saveBackedGradientCapture).not.toHaveBeenCalled();
    expect(hook.result.current.error).toBe("box_guide_unstable");
    expect(hook.result.current.session?.index).toBe(0);
  });

  it("restores an unconfirmed final save after remount and retries it with the BOX disconnected", async () => {
    const hook = await mount();
    vi.mocked(saveBackedGradientCapture).mockRejectedValueOnce(new Error("network timeout"));
    act(() => hook.result.current.startDataset(dataset));
    await feed(12);
    expect(hook.result.current.phase).toBe("error");
    expect(hook.result.current.session?.index).toBe(0);
    const request = vi.mocked(saveBackedGradientCapture).mock.calls[0][1];
    expect((await restoreGuideCheckpoint()).pending?.request.measurement?.measurement_id).toBe(request.measurement!.measurement_id);
    hook.unmount();
    useLuminaBoxGuidedSerialStore.setState({ status: "disconnected" });
    const restored = await mount();
    act(() => restored.result.current.resume());
    await waitForGuide(() => expect(restored.result.current.phase).toBe("done"));
    expect(vi.mocked(saveBackedGradientCapture).mock.calls[1][1]).toEqual(request);
    expect(BoxGuideReader.prototype.measure).toHaveBeenCalledTimes(1);
    expect(restored.result.current.phase).toBe("done");
    expect((await restoreGuideCheckpoint()).pending).toBeNull();
  });

  it("pauses before a stable stop and leaves live display active without saving", async () => {
    const hook = await mount();
    act(() => hook.result.current.startDataset(dataset));
    await feed(2);
    act(() => hook.result.current.pause());
    await feed(12);
    expect(hook.result.current.phase).toBe("paused");
    expect(BoxGuideReader.prototype.measure).not.toHaveBeenCalled();
    expect(saveBackedGradientCapture).not.toHaveBeenCalled();
    expect(hook.result.current.session?.index).toBe(0);
    expect(useLuminaBoxGuidedSerialStore.getState().panelFrame?.live?.ready).toBe(true);
  });

  it("provides a manual fallback for a stable zero reading without treating it as invalid", async () => {
    const hook = await mount();
    vi.mocked(BoxGuideReader.prototype.measure).mockImplementation(async () => measurement(++sequence));
    act(() => hook.result.current.startDataset(dataset));
    await feed(9, [0, 0, 0]);
    expect(hook.result.current.phase).toBe("confirm");
    expect(saveBackedGradientCapture).not.toHaveBeenCalled();
    act(() => hook.result.current.confirmPosition());
    await feed(9, [0, 0, 0]);
    expect(saveBackedGradientCapture).toHaveBeenCalledOnce();
    expect(vi.mocked(saveBackedGradientCapture).mock.calls[0][1].measurement).toMatchObject({ reflectance_xyz: [0, 0, 0] });
    expect(hook.result.current.phase).toBe("done");
  });

  it("does not advance again while stationary, then records the next distinct plateau once", async () => {
    delete dataset.selected_capture_ids["W:K:0.16"];
    const hook = await mount();
    vi.mocked(BoxGuideReader.prototype.measure).mockImplementation(async (patch) => measurement(++sequence,
      patch === 0 ? [12, 13, 14] : [25, 26, 27], patch === 0 ? 0.08 : 0.16));
    act(() => hook.result.current.startDataset(dataset));
    await feed(24);
    expect(saveBackedGradientCapture).toHaveBeenCalledOnce();
    expect(hook.result.current.session?.index).toBe(1);
    await feed(12, [25, 26, 27]);
    expect(saveBackedGradientCapture).toHaveBeenCalledTimes(2);
    expect(BoxGuideReader.prototype.measure).toHaveBeenCalledTimes(2);
    expect(hook.result.current.phase).toBe("done");
  });

  it("manual mode requires confirmation even for an otherwise unambiguous plateau", async () => {
    const hook = await mount();
    act(() => hook.result.current.setCaptureMode("manual"));
    act(() => hook.result.current.startDataset(dataset));
    await feed(10);
    expect(BoxGuideReader.prototype.measure).not.toHaveBeenCalled();
    act(() => hook.result.current.confirmPosition());
    await feed(10);
    expect(saveBackedGradientCapture).toHaveBeenCalledOnce();
  });

  it("restores the previous plateau after remount so resuming cannot count the stationary patch twice", async () => {
    delete dataset.selected_capture_ids["W:K:0.16"];
    const hook = await mount();
    vi.mocked(BoxGuideReader.prototype.measure).mockImplementation(async (patch) => measurement(++sequence,
      patch === 0 ? [12, 13, 14] : [25, 26, 27], patch === 0 ? 0.08 : 0.16));
    act(() => hook.result.current.startDataset(dataset));
    await feed(12);
    act(() => hook.result.current.pause());
    await act(async () => { await vi.advanceTimersByTimeAsync(200); });
    expect(saveBackedGradientCapture).toHaveBeenCalledOnce();
    hook.unmount();
    useLuminaBoxGuidedSerialStore.setState({ status: "connected", panelFrame: { ...panel, live_supported: true, receivedAt: Date.now() } });
    const restored = await mount();
    act(() => restored.result.current.resume());
    await feed(15);
    expect(saveBackedGradientCapture).toHaveBeenCalledOnce();
    expect(restored.result.current.session?.index).toBe(1);
    await feed(12, [25, 26, 27]);
    expect(saveBackedGradientCapture).toHaveBeenCalledTimes(2);
    expect(restored.result.current.phase).toBe("done");
  });
});
