import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LuminaBoxMaterialPanel from "../components/LuminaBoxMaterialPanel";
import * as captureApi from "../api/luminaBoxBackedGradient";
import * as materialApi from "../api/luminaBoxMaterials";
import { parseLuminaBoxFrame, type LuminaBoxCaptureResult, type LuminaBoxMeasurement } from "../api/luminaBoxSerial";
import { useLuminaBoxBackedGradientSerialStore } from "../stores/luminaBoxBackedGradientSerialStore";
import { createLuminaBoxSerialStore } from "../stores/luminaBoxSerialStore";
import { useLuminaBoxMaterialNavigation } from "../stores/luminaBoxMaterialNavigation";
import { DEFAULT_SETTINGS, useSettingsStore } from "../stores/settingsStore";
import { translations } from "../i18n/translations";
import { BACKED_GRADIENT_DRAFT_KEY } from "../utils/luminaBoxBackedGradientCapture";
import { appendGradientCapture, completeGradientDataset, gradientDataset, gradientRun } from "./fixtures/backedGradient";
import wire from "./fixtures/lumina-box-seven-thickness-v3.jsonl?raw";

vi.mock("../api/luminaBoxBackedGradient", async (original) => ({ ...(await original<typeof captureApi>()),
  listBackedGradientDatasets: vi.fn(), loadBackedGradientDataset: vi.fn(), saveBackedGradientCapture: vi.fn(),
  selectBackedGradientCapture: vi.fn(), importBackedGradientDataset: vi.fn(),
}));
vi.mock("../api/luminaBoxMaterials", async (original) => ({ ...(await original<typeof materialApi>()),
  listLuminaBoxBackingReferences: vi.fn(), createLuminaBoxMaterialDataset: vi.fn(), createLuminaBoxBackingDataset: vi.fn(),
  createLuminaBoxBlackWhitePair: vi.fn(), listLuminaBoxBackingMaterials: vi.fn(), createLuminaBoxBackingMaterialDataset: vi.fn(),
  listLuminaBoxMaterialFits: vi.fn(), startLuminaBoxMaterialFit: vi.fn(), loadLuminaBoxMaterialFit: vi.fn(),
  loadLuminaBoxMaterialFitResult: vi.fn(), saveLuminaBoxMaterialArchive: vi.fn(),
}));

type Receiver = (value: LuminaBoxMeasurement) => LuminaBoxCaptureResult | Promise<LuminaBoxCaptureResult>;
let dataset: materialApi.LuminaBoxMaterialDataset;
let receiver: Receiver | null;
let scope = 0;
const reference = { reference_id: "reference-1", name: "PETG white / black", white_name: "KYNIX PETG White", black_name: "KYNIX PETG Black",
  source_dataset_id: "dataset-1", created_at: "2026-10-07T00:00:00Z" };
const whiteBacking: materialApi.LuminaBoxBackingMaterial = { material_id: "white-1", role: "W", name: "KYNIX PETG White", status: "ready" };
const blackBacking: materialApi.LuminaBoxBackingMaterial = { material_id: "black-1", role: "K", name: "KYNIX PETG Black", status: "ready" };
const chooseBackings = (white = "KYNIX PETG White", black = "KYNIX PETG Black") => {
  fireEvent.click(screen.getByRole("combobox", { name: "白色背板" }));
  fireEvent.click(screen.getByRole("option", { name: white }));
  fireEvent.click(screen.getByRole("combobox", { name: "黑色背板" }));
  fireEvent.click(screen.getByRole("option", { name: black }));
};
const singleMaterial = () => {
  const full = completeGradientDataset();
  const captures = full.captures.filter((record) => record.sample_role === "coated" && record.material_symbol === "R");
  const ids = new Set(captures.map((record) => record.record_id));
  return { ...full, name: "PETG Red", workflow: { kind: "material", material_symbol: "R", reference_id: reference.reference_id },
    captures, selected_capture_ids: Object.fromEntries(Object.entries(full.selected_capture_ids).filter(([, id]) => ids.has(id))) } as materialApi.LuminaBoxMaterialDataset;
};
const separateWhiteBacking = (): materialApi.LuminaBoxMaterialDataset => {
  const full = completeGradientDataset();
  const captures = full.captures.filter((record) => record.sample_role === "bare_backing" && record.backing === "W"
    || record.material_symbol === "W" && record.backing === "K");
  const ids = new Set(captures.map((record) => record.record_id));
  return { ...full, dataset_id: "white-capture", name: whiteBacking.name,
    workflow: { kind: "backing_material", material_symbol: "W", backing_material_id: whiteBacking.material_id,
      opposite_material_id: blackBacking.material_id, opposite_name: blackBacking.name }, captures,
    selected_capture_ids: Object.fromEntries(Object.entries(full.selected_capture_ids).filter(([, id]) => ids.has(id))) };
};
const originalSerial = Object.getOwnPropertyDescriptor(navigator, "serial");

beforeEach(() => {
  vi.resetAllMocks(); localStorage.clear(); dataset = singleMaterial(); receiver = null;
  useSettingsStore.setState({ ...DEFAULT_SETTINGS });
  useLuminaBoxMaterialNavigation.setState({ captureRequest: { datasetId: dataset.dataset_id, materialSymbol: "R" }, creationKind: "material", lastCaptureArchive: null, libraryProfileKind: "stage_a" });
  Object.defineProperty(navigator, "serial", { configurable: true, value: { requestPort: vi.fn() } });
  useLuminaBoxBackedGradientSerialStore.setState({ status: "disconnected", mode: "unknown", issue: null, captureId: "scope-0", pendingCount: 0,
    lastError: null, trace: [],
    connect: vi.fn((callback: Receiver) => { receiver = callback; useLuminaBoxBackedGradientSerialStore.setState({ status: "connected", mode: "reliable" }); }),
    disconnect: vi.fn(async () => undefined), replay: vi.fn(),
    resetCapture: vi.fn(() => useLuminaBoxBackedGradientSerialStore.setState({ captureId: `scope-${++scope}`, pendingCount: 0 })),
  });
  vi.mocked(captureApi.listBackedGradientDatasets).mockImplementation(async () => [dataset]);
  vi.mocked(captureApi.loadBackedGradientDataset).mockImplementation(async () => dataset);
  vi.mocked(captureApi.saveBackedGradientCapture).mockImplementation(async (_id, request) => {
    const response = appendGradientCapture(dataset, request); dataset = { ...response.dataset, workflow: dataset.workflow }; return { ...response, dataset };
  });
  vi.mocked(materialApi.listLuminaBoxBackingReferences).mockResolvedValue([reference]);
  vi.mocked(materialApi.listLuminaBoxBackingMaterials).mockResolvedValue([whiteBacking, blackBacking]);
  vi.mocked(materialApi.listLuminaBoxMaterialFits).mockResolvedValue([]);
  vi.mocked(materialApi.startLuminaBoxMaterialFit).mockImplementation(async () => ({ ...gradientRun, dataset_id: dataset.dataset_id,
    dataset_revision: dataset.revision, fit_mode: "material", material_symbol: "R", reference_id: reference.reference_id, status: "complete" }));
  vi.mocked(materialApi.loadLuminaBoxMaterialFitResult).mockImplementation(async () => ({ status: "complete", estimated_rgb: [180, 50, 60], rmse_pp: 1,
    selected_record_ids: Object.values(dataset.selected_capture_ids) }));
  vi.mocked(materialApi.saveLuminaBoxMaterialArchive).mockResolvedValue({ status: "ok", message: "Material saved", material: {
    material_name: "PETG Red", directory_name: "petg-red", material_file_url: "/api/files/red", estimated_rgb: [180, 50, 60],
  } });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); if (originalSerial) Object.defineProperty(navigator, "serial", originalSerial); else Reflect.deleteProperty(navigator, "serial"); });

describe("Lumina Box material workflow", () => {
  it("defaults to a new profile even after restoring the previous material's selection", async () => {
    useLuminaBoxMaterialNavigation.setState({ captureRequest: null });
    localStorage.setItem(BACKED_GRADIENT_DRAFT_KEY, JSON.stringify({ datasetId: dataset.dataset_id,
      target: { material_symbol: "R", backing: "W", sample_role: "coated" }, manualThickness: "0.08",
      manualXYZ: ["", "", ""], sampleName: "", notes: "" }));
    const view = render(<LuminaBoxMaterialPanel />);
    expect(await screen.findByTestId("box-material-create-form")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Lumina Box 耗材采集" })).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: translations.lumina_box_material_new.zh })).toBeInTheDocument();
    const toolbar = within(screen.getByTestId("box-material-toolbar"));
    expect(toolbar.getByRole("button", { name: translations.lumina_box_material_new.zh })).toBeInTheDocument();
    expect(toolbar.queryByRole("button", { name: "连接 Lumina Box" })).not.toBeInTheDocument();
    await waitFor(() => expect(captureApi.loadBackedGradientDataset).toHaveBeenCalledWith(dataset.dataset_id));
    expect(screen.getByLabelText("耗材名称")).toHaveValue("");
    expect(screen.queryByTestId("box-material-measurements")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "连接 Lumina Box" })).not.toBeInTheDocument();
    view.unmount();
    useLuminaBoxMaterialNavigation.setState({ captureRequest: { datasetId: dataset.dataset_id, materialSymbol: "R" } });
    const resumed = render(<LuminaBoxMaterialPanel />);
    await screen.findByTestId("box-material-measurements");
    expect(screen.queryByTestId("box-material-create-form")).not.toBeInTheDocument();
    resumed.unmount();
    render(<LuminaBoxMaterialPanel />);
    expect(await screen.findByTestId("box-material-create-form")).toBeInTheDocument();
    expect(screen.queryByTestId("box-material-measurements")).not.toBeInTheDocument();
  });

  it("retains unsaved manual readings while opening the new-profile form by default", async () => {
    useLuminaBoxMaterialNavigation.setState({ captureRequest: null });
    localStorage.setItem(BACKED_GRADIENT_DRAFT_KEY, JSON.stringify({ datasetId: dataset.dataset_id,
      target: { material_symbol: "R", backing: "K", sample_role: "coated" }, manualThickness: "0.64",
      manualXYZ: ["0", "102.4", "3.2"], sampleName: "", notes: "" }));
    render(<LuminaBoxMaterialPanel />);
    await screen.findByRole("button", { name: "取消" });
    expect(await screen.findByTestId("box-material-create-form")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    await screen.findByTestId("box-material-measurements");
    expect(screen.getByLabelText("X")).toHaveValue(0);
    expect(screen.getByLabelText("Y")).toHaveValue(102.4);
    expect(screen.getByLabelText("Z")).toHaveValue(3.2);
  });

  it("shows the original unsaved material instead of assigning its readings or identity to a requested archive", async () => {
    const requested = { ...singleMaterial(), dataset_id: "other-material", name: "Other dataset" };
    useLuminaBoxMaterialNavigation.setState({ captureRequest: { datasetId: requested.dataset_id, materialSymbol: "R",
      archive: { name: "Other archive", brand: "Other brand", material_type: "PLA", directoryName: "other-archive" } } });
    vi.mocked(captureApi.listBackedGradientDatasets).mockResolvedValue([dataset, requested]);
    vi.mocked(captureApi.loadBackedGradientDataset).mockImplementation(async (id) => id === requested.dataset_id ? requested : dataset);
    localStorage.setItem(BACKED_GRADIENT_DRAFT_KEY, JSON.stringify({ datasetId: dataset.dataset_id,
      target: { material_symbol: "R", backing: "K", sample_role: "coated" }, manualThickness: "0.64",
      manualXYZ: ["0", "102.4", "3.2"], sampleName: "", notes: "" }));
    const view = render(<LuminaBoxMaterialPanel />);
    await screen.findByTestId("box-material-measurements");
    expect(screen.getByRole("heading", { name: "PETG Red" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Other archive" })).not.toBeInTheDocument();
    expect(screen.getByTestId("box-material-current-sample")).toHaveTextContent("黑底 · 0.64 mm");
    expect(screen.getByLabelText("X")).toHaveValue(0);
    expect(screen.getByText("手工读数尚未保存。请先保存或清空输入，再换样片或生成色卡。")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "保存读数" }));
    await waitFor(() => expect(captureApi.saveBackedGradientCapture).toHaveBeenCalledWith("dataset-1",
      expect.objectContaining({ material_symbol: "R", backing: "K", overlay_mm: .64, reflectance_percent_xyz: [0, 102.4, 3.2] })));
    await waitFor(() => expect(JSON.parse(localStorage.getItem(BACKED_GRADIENT_DRAFT_KEY)!).manualXYZ).toEqual(["", "", ""]));
    view.unmount();
    useLuminaBoxMaterialNavigation.setState({ captureRequest: { datasetId: requested.dataset_id, materialSymbol: "R",
      archive: { name: "Other archive", brand: "Other brand", material_type: "PLA", directoryName: "other-archive" } } });
    render(<LuminaBoxMaterialPanel />);
    await screen.findByRole("heading", { name: "Other archive" });
  });

  it("allows one material's fourteen readings to generate and save an archive", async () => {
    render(<LuminaBoxMaterialPanel />);
    await screen.findByTestId("box-material-measurements");
    await waitFor(() => expect(screen.getByRole("button", { name: "生成耗材档案" })).not.toBeDisabled());
    expect(screen.getByTestId("lumina-box-progress-bar")).toHaveTextContent("14 / 14");
    expect(within(screen.getByTestId("box-material-measurements")).getAllByRole("button")).toHaveLength(14);
    expect(screen.queryByText("补收未确认数据")).not.toBeInTheDocument();
    expect(screen.queryByTestId("lumina-box-connection-diagnostics")).not.toBeInTheDocument();
    expect(screen.queryByText("内部验证档")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "生成耗材档案" }));
    await screen.findByRole("button", { name: "保存到耗材库" });
    expect(screen.getByRole("button", { name: translations.lumina_box_material_regenerate.zh })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "生成耗材档案" })).not.toBeInTheDocument();
    expect(materialApi.startLuminaBoxMaterialFit).toHaveBeenCalledWith(dataset.dataset_id, false, "R", reference.reference_id);
    fireEvent.click(screen.getByRole("button", { name: "保存到耗材库" }));
    await screen.findByText("已保存到耗材库");
    expect(materialApi.saveLuminaBoxMaterialArchive).toHaveBeenCalledWith(gradientRun.fit_id, expect.objectContaining({ name: "PETG Red", overwrite: false }));
  });

  it.each(["connection_failed", "connection_lost", "operation_timeout", "wrong_device", "device_not_functioning"] as const)(
    "shows the specific connection error and its diagnostics for %s", async (issue) => {
      render(<LuminaBoxMaterialPanel />);
      await screen.findByTestId("box-material-measurements");
      const lastError = `Native serial failure: ${issue}`;
      const trace = [{ at: 100, event: "open_failed", detail: lastError }];
      act(() => useLuminaBoxBackedGradientSerialStore.setState({ issue, lastError, trace }));
      expect(screen.getByText(translations[`lumina_box_serial_${issue}`].zh)).toBeInTheDocument();
      expect(screen.getByTestId("lumina-box-connection-diagnostics")).toBeInTheDocument();
      expect(screen.queryByTestId("lumina-box-diagnostics-text")).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: translations.lumina_box_serial_diagnostics_view.zh }));
      const diagnostics = JSON.parse((screen.getByTestId("lumina-box-diagnostics-text") as HTMLTextAreaElement).value);
      expect(diagnostics).toEqual(expect.objectContaining({ issue, lastError, trace }));
      expect(screen.getByRole("button", { name: translations.lumina_box_serial_connect.zh })).not.toBeDisabled();
      act(() => useLuminaBoxBackedGradientSerialStore.setState({ issue: null }));
      expect(screen.queryByTestId("lumina-box-connection-diagnostics")).not.toBeInTheDocument();
    },
  );

  it.each([null, "invalid_measurement", "storage_unavailable"] as const)(
    "keeps connection diagnostics hidden without a connection error: %s", async (issue) => {
      useLuminaBoxBackedGradientSerialStore.setState({ issue });
      render(<LuminaBoxMaterialPanel />);
      await screen.findByTestId("box-material-measurements");
      expect(screen.queryByTestId("lumina-box-connection-diagnostics")).not.toBeInTheDocument();
    },
  );

  it("does not flash a failed-save alert while a manual reading is being saved", async () => {
    let finish!: (response: Awaited<ReturnType<typeof captureApi.saveBackedGradientCapture>>) => void;
    vi.mocked(captureApi.saveBackedGradientCapture).mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    render(<LuminaBoxMaterialPanel />);
    await screen.findByTestId("box-material-measurements");
    fireEvent.click(screen.getByRole("button", { name: "手动输入" }));
    ["20", "10", "3"].forEach((value, index) => fireEvent.change(screen.getByLabelText(["X", "Y", "Z"][index]), { target: { value } }));
    fireEvent.click(screen.getByRole("button", { name: "保存读数" }));
    expect(screen.queryByText("读数尚未保存成功，请重试。")).not.toBeInTheDocument();
    const request = vi.mocked(captureApi.saveBackedGradientCapture).mock.calls[0][1];
    await act(async () => { finish(appendGradientCapture(dataset, request)); });
    expect(screen.queryByText("读数尚未保存成功，请重试。")).not.toBeInTheDocument();
  });

  it("blocks discarding an in-flight save and still permits retrying the original failed reading", async () => {
    let rejectSave!: (reason: Error) => void;
    vi.mocked(captureApi.saveBackedGradientCapture).mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectSave = reject; }));
    render(<LuminaBoxMaterialPanel />);
    await screen.findByTestId("box-material-measurements");
    fireEvent.click(screen.getByRole("button", { name: "手动输入" }));
    ["20", "10", "3"].forEach((value, index) => fireEvent.change(screen.getByLabelText(["X", "Y", "Z"][index]), { target: { value } }));
    fireEvent.click(screen.getByRole("button", { name: "保存读数" }));
    const originalScope = useLuminaBoxBackedGradientSerialStore.getState().captureId;
    const originalRequest = vi.mocked(captureApi.saveBackedGradientCapture).mock.calls[0][1];
    expect(screen.getByRole("button", { name: "放弃待读数…" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "放弃待读数…" }));
    expect(screen.queryByRole("button", { name: "确认放弃待读数" })).not.toBeInTheDocument();
    expect(useLuminaBoxBackedGradientSerialStore.getState().captureId).toBe(originalScope);
    await act(async () => { rejectSave(new Error("offline")); });
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    await waitFor(() => expect(JSON.parse(localStorage.getItem(BACKED_GRADIENT_DRAFT_KEY)!).manualXYZ).toEqual(["", "", ""]));
    expect(captureApi.saveBackedGradientCapture).toHaveBeenCalledTimes(2);
    expect(captureApi.saveBackedGradientCapture).toHaveBeenLastCalledWith(dataset.dataset_id, originalRequest);
    expect(useLuminaBoxBackedGradientSerialStore.getState().captureId).toBe(originalScope);
    expect(screen.getByLabelText("X")).toHaveValue(null);
  });

  function serialFixture() {
    let stream!: ReadableStreamDefaultController<Uint8Array>;
    const commands: Record<string, unknown>[] = [];
    const port = {
      readable: new ReadableStream<Uint8Array>({ start(controller) { stream = controller; } }),
      writable: new WritableStream<Uint8Array>({ write(bytes) { commands.push(JSON.parse(new TextDecoder().decode(bytes))); } }),
      open: vi.fn(async () => undefined), close: vi.fn(async () => undefined),
    };
    const transport = createLuminaBoxSerialStore(() => ({ requestPort: async () => port }), { storageNamespace: "public-rejection-recovery" });
    useLuminaBoxBackedGradientSerialStore.setState(transport.getState());
    const unsubscribe = transport.subscribe((state) => useLuminaBoxBackedGradientSerialStore.setState(state));
    const send = (frame: unknown) => stream.enqueue(new TextEncoder().encode(`${JSON.stringify(frame)}\n`));
    const pong = (pendingCount: number) => send({ protocol: "lumina-box", version: 3, type: "pong",
      capture_id: transport.getState().captureId, boot_id: "fixture-device-boot", pending_count: pendingCount, dropped_count: 0 });
    return { commands, transport, unsubscribe, send, pong };
  }

  it("ACKs the exact USB delivery only after confirmed storage and replay", async () => {
    const { commands, transport, unsubscribe, send, pong } = serialFixture();
    const xyz = [120, 97, 98] as [number, number, number];
    const detail = { code: "box_reflectance_out_of_range", reflectance_percent_xyz: xyz };
    const parsed = wire.trim().split(/\r?\n/).map(parseLuminaBoxFrame)
      .find(frame => frame.kind === "delivery" && frame.measurement.mode === "reflect");
    if (parsed?.kind !== "delivery") throw new Error("Missing device fixture");
    const measurement = { ...parsed.measurement, reflectance_xyz: xyz };
    let finish!: (response: Awaited<ReturnType<typeof captureApi.saveBackedGradientCapture>>) => void;
    vi.mocked(captureApi.saveBackedGradientCapture)
      .mockRejectedValueOnce({ response: { status: 422, data: { detail } } })
      .mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    const view = render(<LuminaBoxMaterialPanel />);
    try {
      await screen.findByTestId("box-material-measurements");
      fireEvent.click(screen.getByRole("button", { name: "连接 Lumina Box" }));
      await waitFor(() => expect(transport.getState().status).toBe("handshaking"));
      await act(async () => { pong(1); });
      const delivery = { protocol: "lumina-box", version: 3, type: "delivery", capture_id: transport.getState().captureId, measurement };
      await act(async () => { send(delivery); });
      const confirm = await screen.findByRole("button", { name: translations.box_reflectance_confirm_anomaly.zh });
      await waitFor(() => expect(commands.some(command => command.type === "reject")).toBe(true));
      fireEvent.click(confirm);
      expect(confirm).toBeDisabled();
      expect(confirm).toHaveAttribute("aria-busy", "true");
      expect(commands.some(command => command.type === "ack" || command.type === "replay")).toBe(false);
      const request = vi.mocked(captureApi.saveBackedGradientCapture).mock.calls[1][1];
      expect(request).toMatchObject({ measurement, allow_anomalous_reference: true });
      await act(async () => { finish(appendGradientCapture(dataset, request)); });
      await waitFor(() => expect(commands.some(command => command.type === "replay")).toBe(true));
      expect(commands.some(command => command.type === "ack")).toBe(false);
      await act(async () => { send(delivery); });
      await waitFor(() => expect(commands.filter(command => command.type === "ack")).toEqual([
        expect.objectContaining({ capture_id: delivery.capture_id, measurement_id: measurement.measurement_id }),
      ]));
      expect(captureApi.saveBackedGradientCapture).toHaveBeenCalledTimes(2);
    } finally {
      view.unmount();
      await transport.getState().disconnect();
      unsubscribe();
    }
  });

  it("recovers from a rejected device reading after confirmation without ACKing it or deleting saved samples", async () => {
    const { commands, transport, unsubscribe, send, pong } = serialFixture();
    const rejected = wire.trim().split(/\r?\n/).map(parseLuminaBoxFrame)
      .find((frame) => frame.kind === "delivery" && frame.measurement.mode === "transmit");
    if (rejected?.kind !== "delivery") throw new Error("Missing transmit firmware fixture");
    const savedCaptures = structuredClone(dataset.captures);
    const view = render(<LuminaBoxMaterialPanel />);
    try {
      await screen.findByTestId("box-material-measurements");
      fireEvent.click(screen.getByRole("button", { name: "连接 Lumina Box" }));
      await waitFor(() => expect(transport.getState().status).toBe("handshaking"));
      await act(async () => { pong(0); });
      const originalScope = transport.getState().captureId;
      await act(async () => {
        send({ protocol: "lumina-box", version: 3, type: "delivery", capture_id: originalScope, measurement: rejected.measurement });
      });
      await waitFor(() => expect(commands.some((command) => command.type === "reject")).toBe(true));
      await act(async () => { pong(1); });
      expect(screen.getByRole("button", { name: "黑底 0.08 mm" })).toBeDisabled();
      fireEvent.click(screen.getByRole("button", { name: "放弃待读数…" }));
      expect(transport.getState().captureId).toBe(originalScope);
      fireEvent.click(screen.getByRole("button", { name: "确认放弃待读数" }));
      expect(transport.getState().captureId).not.toBe(originalScope);
      await waitFor(() => expect(commands.some((command) => command.type === "hello" && command.capture_id === transport.getState().captureId)).toBe(true));
      await act(async () => { pong(0); });
      expect(screen.getByRole("button", { name: "黑底 0.08 mm" })).not.toBeDisabled();
      expect(screen.getByTestId("lumina-box-progress-bar")).toHaveTextContent("14 / 14");
      expect(dataset.captures).toEqual(savedCaptures);
      expect(captureApi.saveBackedGradientCapture).not.toHaveBeenCalled();
      expect(commands.some((command) => command.type === "ack")).toBe(false);
      fireEvent.click(screen.getByRole("button", { name: "黑底 0.08 mm" }));
      expect(screen.getByTestId("box-material-current-sample")).toHaveTextContent("黑底 · 0.08 mm");
    } finally {
      view.unmount();
      await transport.getState().disconnect();
      unsubscribe();
    }
  });

  it("resumes a run after its backing parameters advance to a newer version", async () => {
    dataset.workflow = { kind: "material", material_symbol: "R", reference_id: "reference-1", backing_id: "backing-a" };
    vi.mocked(materialApi.listLuminaBoxBackingReferences).mockResolvedValue([{ ...reference, reference_id: "reference-2", backing_id: "backing-a", version: 2 }]);
    vi.mocked(materialApi.listLuminaBoxMaterialFits).mockResolvedValue([{ ...gradientRun, dataset_id: dataset.dataset_id, dataset_revision: dataset.revision,
      fit_mode: "material", material_symbol: "R", reference_id: "reference-1", capture_reference_id: "reference-1",
      fitted_reference_id: "reference-2", backing_id: "backing-a" }]);
    render(<LuminaBoxMaterialPanel />);
    await screen.findByRole("button", { name: "保存到耗材库" });
    expect(screen.getByRole("button", { name: translations.lumina_box_material_regenerate.zh })).toBeInTheDocument();
  });

  it("keeps the generated material available when completing it publishes a new backing version", async () => {
    dataset.workflow = { kind: "material", material_symbol: "R", reference_id: "reference-1", backing_id: "backing-a" };
    vi.mocked(materialApi.listLuminaBoxBackingReferences)
      .mockResolvedValueOnce([{ ...reference, backing_id: "backing-a", version: 1 }])
      .mockResolvedValue([{ ...reference, reference_id: "reference-2", backing_id: "backing-a", version: 2 }]);
    vi.mocked(materialApi.startLuminaBoxMaterialFit).mockResolvedValue({ ...gradientRun,
      dataset_id: dataset.dataset_id, dataset_revision: dataset.revision, fit_mode: "material", material_symbol: "R",
      reference_id: "reference-1", capture_reference_id: "reference-1", fitted_reference_id: "reference-2", backing_id: "backing-a",
    });
    render(<LuminaBoxMaterialPanel />);
    await waitFor(() => expect(screen.getByRole("button", { name: "生成耗材档案" })).not.toBeDisabled());
    fireEvent.click(screen.getByRole("button", { name: "生成耗材档案" }));
    await screen.findByRole("button", { name: "保存到耗材库" });
    await waitFor(() => expect(materialApi.listLuminaBoxBackingReferences).toHaveBeenCalledTimes(2));
    expect(materialApi.startLuminaBoxMaterialFit).toHaveBeenCalledWith(dataset.dataset_id, false, "R", "reference-1");
    expect(materialApi.listLuminaBoxMaterialFits).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "保存到耗材库" }));
    await screen.findByText("已保存到耗材库");
  });

  it("does not replace a newly generated result with a late historical-fit response", async () => {
    let finishListing!: (runs: materialApi.LuminaBoxMaterialFitRun[]) => void;
    vi.mocked(materialApi.listLuminaBoxMaterialFits).mockImplementationOnce(() => new Promise((resolve) => { finishListing = resolve; }));
    render(<LuminaBoxMaterialPanel />);
    await waitFor(() => expect(screen.getByRole("button", { name: "生成耗材档案" })).not.toBeDisabled());
    fireEvent.click(screen.getByRole("button", { name: "生成耗材档案" }));
    await screen.findByRole("button", { name: "保存到耗材库" });
    await act(async () => { finishListing([]); });
    expect(screen.getByRole("button", { name: "保存到耗材库" })).toBeInTheDocument();
  });

  it("preserves the saved archive identity when measuring it again", async () => {
    useLuminaBoxMaterialNavigation.setState({ captureRequest: { datasetId: dataset.dataset_id, materialSymbol: "R",
      archive: { name: "PETG红色", brand: "KYNIX", material_type: "PETG", directoryName: "renamed-existing" } } });
    render(<LuminaBoxMaterialPanel />);
    await waitFor(() => expect(screen.getByRole("button", { name: "生成耗材档案" })).not.toBeDisabled());
    fireEvent.click(screen.getByRole("button", { name: "生成耗材档案" }));
    fireEvent.click(await screen.findByRole("button", { name: "保存到耗材库" }));
    await waitFor(() => expect(materialApi.saveLuminaBoxMaterialArchive).toHaveBeenCalledWith(gradientRun.fit_id,
      expect.objectContaining({ name: "PETG红色", brand: "KYNIX", material_type: "PETG" })));
  });

  it("creates a single named filament without asking for other colors", async () => {
    useLuminaBoxMaterialNavigation.setState({ captureRequest: null });
    vi.mocked(captureApi.listBackedGradientDatasets).mockResolvedValue([]);
    vi.mocked(materialApi.createLuminaBoxMaterialDataset).mockResolvedValue({ ...dataset, dataset_id: "new-arbitrary-color",
      name: "Orange PETG", materials: { material: "Orange PETG" }, captures: [], selected_capture_ids: {},
      workflow: { kind: "material", material_symbol: "material", reference_id: reference.reference_id } });
    render(<LuminaBoxMaterialPanel />);
    await screen.findByTestId("box-material-create-form");
    fireEvent.change(screen.getByLabelText("耗材名称"), { target: { value: "Orange PETG" } });
    expect(screen.queryByRole("combobox", { name: "颜色" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "开始采集" })).toBeDisabled();
    await waitFor(() => expect(screen.getByRole("combobox", { name: "白色背板" })).not.toBeDisabled());
    chooseBackings();
    await waitFor(() => expect(screen.getByRole("button", { name: "开始采集" })).not.toBeDisabled());
    fireEvent.click(screen.getByRole("button", { name: "开始采集" }));
    await screen.findByTestId("box-material-measurements");
    expect(materialApi.createLuminaBoxMaterialDataset).toHaveBeenCalledWith({ name: "Orange PETG", brand: "", material_type: "", white_backing_id: whiteBacking.material_id, black_backing_id: blackBacking.material_id });
    expect(screen.getByTestId("box-material-cell-material:W:0.08")).toBeInTheDocument();
    expect(screen.queryByLabelText("白色背板耗材名称")).not.toBeInTheDocument();
  });

  it("offers separate backing capture at the same level as new and remeasure", async () => {
    useLuminaBoxMaterialNavigation.setState({ captureRequest: null });
    vi.mocked(captureApi.listBackedGradientDatasets).mockResolvedValue([]);
    vi.mocked(materialApi.listLuminaBoxBackingReferences).mockResolvedValue([]);
    vi.mocked(materialApi.listLuminaBoxBackingMaterials).mockResolvedValue([]);
    render(<LuminaBoxMaterialPanel />);
    await screen.findByText(/新建耗材档案前/);
    const setup = within(screen.getByTestId("box-material-toolbar")).getByRole("button", { name: translations.lumina_box_backing_collect.zh });
    fireEvent.click(setup);
    expect(screen.getAllByLabelText("耗材名称")).toHaveLength(2);
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "颜色" })).not.toBeInTheDocument();
    expect(screen.queryByTestId("box-material-create-form")).not.toBeInTheDocument();
  });

  it("keeps unfinished backing materials out of ordinary material choices", async () => {
    useLuminaBoxMaterialNavigation.setState({ captureRequest: null });
    vi.mocked(materialApi.listLuminaBoxBackingMaterials).mockResolvedValue([
      whiteBacking, blackBacking, { ...whiteBacking, material_id: "draft-white", name: "Unmeasured white", status: "draft" },
      { ...blackBacking, material_id: "measured-black", name: "Awaiting black", status: "measured" },
    ]);
    render(<LuminaBoxMaterialPanel />);
    await waitFor(() => expect(screen.getByRole("combobox", { name: "白色背板" })).not.toBeDisabled());
    fireEvent.click(screen.getByRole("combobox", { name: "白色背板" }));
    expect(screen.queryByRole("option", { name: "Unmeasured white" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("option", { name: "KYNIX PETG White" }));
    fireEvent.click(screen.getByRole("combobox", { name: "黑色背板" }));
    expect(screen.queryByRole("option", { name: "Awaiting black" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("option", { name: "KYNIX PETG Black" }));
    fireEvent.click(screen.getByRole("button", { name: translations.lumina_box_backing_collect.zh }));
    expect(screen.queryByText("Unmeasured white")).not.toBeInTheDocument();
    expect(screen.queryByText("Awaiting black")).not.toBeInTheDocument();
  });

  it("opens a black material from the library in its dedicated eight-reading workflow", async () => {
    dataset = { ...gradientDataset("black-active"), name: "KYNIX PETG Black", workflow: { kind: "backing_material", material_symbol: "K",
      backing_material_id: blackBacking.material_id, opposite_material_id: whiteBacking.material_id } };
    useLuminaBoxMaterialNavigation.setState({ captureRequest: { datasetId: dataset.dataset_id, materialSymbol: "K" } });
    render(<LuminaBoxMaterialPanel />);
    await screen.findByTestId("box-material-measurements");
    expect(captureApi.loadBackedGradientDataset).toHaveBeenCalledWith("black-active");
    expect(screen.getByTestId("lumina-box-progress-bar")).toHaveTextContent("0 / 8");
    expect(screen.getByTestId("box-material-cell-K:W:0.08")).toBeInTheDocument();
    expect(screen.getByTestId("box-material-cell-bare:K")).toBeInTheDocument();
    expect(screen.queryByTestId("box-material-cell-bare:W")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: translations.lumina_box_material_new.zh })).not.toBeInTheDocument();
  });

  it("creates a subsequent white material against an existing black profile without another creation form", async () => {
    useLuminaBoxMaterialNavigation.setState({ captureRequest: null, creationKind: "backing" });
    vi.mocked(materialApi.createLuminaBoxBackingMaterialDataset).mockResolvedValue(separateWhiteBacking());
    render(<LuminaBoxMaterialPanel />);
    await screen.findByTestId("box-backing-create-form");
    fireEvent.change(screen.getByLabelText("耗材名称"), { target: { value: "Ivory" } });
    fireEvent.click(screen.getByRole("combobox", { name: "制作样片使用的黑色耗材" }));
    expect(screen.queryByRole("option", { name: "使用新的底材" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("option", { name: "KYNIX PETG Black" }));
    fireEvent.click(screen.getByRole("button", { name: "开始采集" }));
    await screen.findByTestId("box-material-measurements");
    expect(materialApi.createLuminaBoxBackingMaterialDataset).toHaveBeenCalledWith({ name: "Ivory", brand: "", material_type: "", role: "W", opposite_material_id: blackBacking.material_id });
  });

  it("creates a new pair despite existing profiles and preserves entries when switching creation mode", async () => {
    useLuminaBoxMaterialNavigation.setState({ captureRequest: null, creationKind: "backing" });
    vi.mocked(materialApi.createLuminaBoxBlackWhitePair).mockResolvedValue(separateWhiteBacking());
    render(<LuminaBoxMaterialPanel />);
    await screen.findByTestId("box-backing-create-form");
    fireEvent.click(screen.getByRole("combobox", { name: "创建方式" }));
    fireEvent.click(screen.getByRole("option", { name: translations.lumina_box_bw_create_pair.zh }));
    expect(screen.queryByRole("combobox", { name: "制作样片使用的黑色耗材" })).not.toBeInTheDocument();
    const white = within(screen.getByRole("group", { name: "白色耗材" }));
    fireEvent.change(white.getByLabelText("耗材名称"), { target: { value: "New White" } });
    expect(screen.getByRole("button", { name: "开始采集白色耗材" })).toBeDisabled();
    fireEvent.change(within(screen.getByRole("group", { name: "黑色耗材" })).getByLabelText("耗材名称"), { target: { value: "New Black" } });
    fireEvent.click(screen.getByRole("combobox", { name: "创建方式" }));
    fireEvent.click(screen.getByRole("option", { name: translations.lumina_box_bw_create_single.zh }));
    expect(screen.getByLabelText("耗材名称")).toHaveValue("New White");
    fireEvent.click(screen.getByRole("combobox", { name: "制作样片使用的黑色耗材" }));
    fireEvent.click(screen.getByRole("option", { name: "KYNIX PETG Black" }));
    fireEvent.click(screen.getByRole("combobox", { name: "创建方式" }));
    fireEvent.click(screen.getByRole("option", { name: translations.lumina_box_bw_create_pair.zh }));
    expect(within(screen.getByRole("group", { name: "黑色耗材" })).getByLabelText("耗材名称")).toHaveValue("New Black");
    fireEvent.click(screen.getByRole("button", { name: "开始采集白色耗材" }));
    await screen.findByTestId("box-material-measurements");
    expect(materialApi.createLuminaBoxBlackWhitePair).toHaveBeenCalledWith({
      white: { name: "New White", brand: "", material_type: "" }, black: { name: "New Black", brand: "", material_type: "" },
    });
    expect(materialApi.createLuminaBoxBackingMaterialDataset).not.toHaveBeenCalled();
  });

  it("requires two explicit independent backing choices and permits cross-brand combinations", async () => {
    const alternative = { ...reference, reference_id: "reference-2", source_dataset_id: "other-backings", name: "Other PETG",
      white_name: "Brand B White", black_name: "Brand C Black" };
    vi.mocked(materialApi.listLuminaBoxBackingReferences).mockResolvedValue([reference, alternative]);
    const otherWhite = { ...whiteBacking, material_id: "white-2", name: "Brand B White" };
    const otherBlack = { ...blackBacking, material_id: "black-2", name: "Brand C Black" };
    vi.mocked(materialApi.listLuminaBoxBackingMaterials).mockResolvedValue([whiteBacking, blackBacking, otherWhite, otherBlack]);
    vi.mocked(materialApi.createLuminaBoxMaterialDataset).mockResolvedValue({ ...dataset, dataset_id: "new-orange",
      name: "Orange", workflow: { kind: "material", material_symbol: "material", reference_id: alternative.reference_id,
        backing_materials: { W: whiteBacking, K: otherBlack } } });
    render(<LuminaBoxMaterialPanel />);
    await screen.findByTestId("box-material-measurements");
    expect(screen.getByTestId("box-material-bound-backings")).toHaveTextContent("KYNIX PETG White");
    expect(screen.getByTestId("box-material-bound-backings")).not.toHaveTextContent("Brand B White");
    fireEvent.click(screen.getByRole("button", { name: "放弃本次采集，返回耗材设置" }));
    fireEvent.change(screen.getByLabelText("耗材名称"), { target: { value: "Orange" } });
    expect(screen.getByRole("combobox", { name: "白色背板" })).toHaveTextContent("请选择实际使用的耗材");
    expect(screen.getByRole("button", { name: "开始采集" })).toBeDisabled();
    fireEvent.click(screen.getByRole("combobox", { name: "白色背板" }));
    fireEvent.click(screen.getByRole("option", { name: "KYNIX PETG White" }));
    expect(screen.getByRole("button", { name: "开始采集" })).toBeDisabled();
    fireEvent.click(screen.getByRole("combobox", { name: "黑色背板" }));
    fireEvent.click(screen.getByRole("option", { name: "Brand C Black" }));
    expect(screen.getByRole("button", { name: "开始采集" })).not.toBeDisabled();
    expect(screen.getByRole("button", { name: translations.lumina_box_material_new.zh })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "开始采集" }));
    await screen.findByTestId("box-material-measurements");
    expect(materialApi.createLuminaBoxMaterialDataset).toHaveBeenCalledWith(expect.objectContaining({ name: "Orange", white_backing_id: "white-1", black_backing_id: "black-2" }));
    expect(screen.getByTestId("box-material-bound-backings")).toHaveTextContent("Brand C Black");
  });

  it("starts a separate capture when changing a saved material's backings", async () => {
    const selectedBefore = { ...dataset.selected_capture_ids };
    render(<LuminaBoxMaterialPanel />);
    await screen.findByTestId("box-material-measurements");
    fireEvent.click(screen.getByRole("button", { name: "放弃本次采集，返回耗材设置" }));
    expect(screen.getByLabelText("耗材名称")).toHaveValue("PETG Red");
    expect(screen.getByRole("combobox", { name: "白色背板" })).toHaveTextContent("请选择实际使用的耗材");
    expect(screen.getByRole("combobox", { name: "黑色背板" })).toHaveTextContent("请选择实际使用的耗材");
    expect(screen.getByRole("button", { name: "开始采集" })).toBeDisabled();
    expect(dataset.selected_capture_ids).toEqual(selectedBefore);
    expect(materialApi.createLuminaBoxMaterialDataset).not.toHaveBeenCalled();
  });

  it("keeps explicit independent choices when a backing's fitted version changes", async () => {
    const original = { ...reference, backing_id: "backing-a", version: 1 };
    const updated = { ...original, reference_id: "reference-2", version: 2 };
    const unrelated = { ...reference, reference_id: "other-reference", backing_id: "backing-b", source_dataset_id: "other-backings",
      white_name: "Unrelated White", black_name: "Unrelated Black" };
    dataset.workflow = { kind: "material", material_symbol: "R", reference_id: reference.reference_id, backing_id: "backing-a" };
    let finishRefresh!: (items: materialApi.LuminaBoxBackingMaterial[]) => void;
    vi.mocked(materialApi.listLuminaBoxBackingReferences).mockResolvedValue([original, unrelated, updated]);
    vi.mocked(materialApi.listLuminaBoxBackingMaterials).mockResolvedValueOnce([whiteBacking, blackBacking])
      .mockImplementation(() => new Promise((resolve) => { finishRefresh = resolve; }));
    vi.mocked(materialApi.listLuminaBoxMaterialFits).mockResolvedValue([{ ...gradientRun,
      dataset_id: dataset.dataset_id, dataset_revision: dataset.revision, fit_mode: "material", material_symbol: "R",
      reference_id: reference.reference_id, backing_id: "backing-a" }]);
    vi.mocked(materialApi.createLuminaBoxMaterialDataset).mockResolvedValue(dataset);
    render(<LuminaBoxMaterialPanel />);
    await screen.findByRole("button", { name: "保存到耗材库" });
    await waitFor(() => expect(materialApi.listLuminaBoxBackingReferences).toHaveBeenCalledTimes(2));
    fireEvent.click(screen.getByRole("button", { name: "放弃本次采集，返回耗材设置" }));
    await act(async () => { finishRefresh([whiteBacking, blackBacking]); });
    fireEvent.change(screen.getByLabelText("耗材名称"), { target: { value: "Purple" } });
    chooseBackings();
    expect(screen.getByRole("combobox", { name: "白色背板" })).toHaveTextContent("KYNIX PETG White");
    expect(screen.getByRole("combobox", { name: "黑色背板" })).toHaveTextContent("KYNIX PETG Black");
    fireEvent.click(screen.getByRole("button", { name: "开始采集" }));
    await waitFor(() => expect(materialApi.createLuminaBoxMaterialDataset).toHaveBeenCalledWith(expect.objectContaining({ white_backing_id: "white-1", black_backing_id: "black-1" })));
  });

  it("distinguishes same-name independent backings by brand and material type", async () => {
    const first = { ...reference, brand: "Brand A", material_type: "PLA", white_name: "White", black_name: "Black" };
    const second = { ...reference, reference_id: "reference-2", brand: "Brand B", material_type: "PETG", white_name: "White", black_name: "Black" };
    vi.mocked(materialApi.listLuminaBoxBackingReferences).mockResolvedValue([first, second]);
    vi.mocked(materialApi.listLuminaBoxBackingMaterials).mockResolvedValue([
      { ...whiteBacking, name: "White", brand: "Brand A", material_type: "PLA" },
      { ...whiteBacking, material_id: "white-2", name: "White", brand: "Brand B", material_type: "PETG" }, blackBacking,
    ]);
    render(<LuminaBoxMaterialPanel />);
    await screen.findByTestId("box-material-measurements");
    fireEvent.click(screen.getByRole("button", { name: "放弃本次采集，返回耗材设置" }));
    fireEvent.click(screen.getByRole("combobox", { name: "白色背板" }));
    expect(screen.getByRole("option", { name: /White.*Brand A.*PLA/ })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: /White.*Brand B.*PETG/ })).toBeInTheDocument();
  });

  it("registers the first pair together and moves explicitly from white to black capture", async () => {
    useLuminaBoxMaterialNavigation.setState({ captureRequest: null });
    vi.mocked(materialApi.listLuminaBoxBackingMaterials).mockResolvedValueOnce([]).mockResolvedValue([
      { ...whiteBacking, status: "measured", dataset_id: "white-capture" },
      { ...blackBacking, status: "draft", active_dataset_id: "black-capture" },
    ]);
    vi.mocked(materialApi.createLuminaBoxBlackWhitePair).mockImplementation(async () => { dataset = separateWhiteBacking(); return dataset; });
    vi.mocked(materialApi.startLuminaBoxMaterialFit).mockImplementation(async () => ({ ...gradientRun,
      dataset_id: dataset.dataset_id, dataset_revision: dataset.revision, fit_mode: "backing_material" }));
    vi.mocked(materialApi.loadLuminaBoxMaterialFitResult).mockImplementation(async () => ({ status: "awaiting_opposite",
      selected_record_ids: Object.values(dataset.selected_capture_ids) }));
    render(<LuminaBoxMaterialPanel />);
    fireEvent.click(await screen.findByRole("button", { name: translations.lumina_box_pair_create.zh }));
    const white = within(screen.getByRole("group", { name: "白色耗材" }));
    const black = within(screen.getByRole("group", { name: "黑色耗材" }));
    fireEvent.change(white.getByLabelText("耗材名称"), { target: { value: "New White" } });
    fireEvent.change(black.getByLabelText("耗材名称"), { target: { value: "New Black" } });
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "开始采集白色耗材" }));
    await screen.findByTestId("box-material-measurements");
    expect(materialApi.createLuminaBoxBlackWhitePair).toHaveBeenCalledWith({
      white: { name: "New White", brand: "", material_type: "" }, black: { name: "New Black", brand: "", material_type: "" },
    });
    expect(screen.getByTestId("lumina-box-progress-bar")).toHaveTextContent("8 / 8");
    expect(screen.getByTestId("box-material-current-sample")).toHaveTextContent("黑底");
    fireEvent.click(screen.getByRole("button", { name: "保存当前耗材采集数据" }));
    const next = await screen.findByRole("button", { name: "继续采集黑色耗材" });
    expect(materialApi.startLuminaBoxMaterialFit).toHaveBeenCalledWith(dataset.dataset_id, "backing_material", "W", "");
    fireEvent.click(next);
    await waitFor(() => expect(captureApi.loadBackedGradientDataset).toHaveBeenCalledWith("black-capture"));
  });

  it("shows the first saved backing as ready once the second backing completes without rewriting its old job", async () => {
    dataset = separateWhiteBacking();
    useLuminaBoxMaterialNavigation.setState({ captureRequest: { datasetId: dataset.dataset_id, materialSymbol: "W" } });
    let finishRefresh!: (items: materialApi.LuminaBoxBackingMaterial[]) => void;
    vi.mocked(materialApi.listLuminaBoxBackingMaterials)
      .mockResolvedValueOnce([{ ...whiteBacking, dataset_id: dataset.dataset_id, dataset_revision: dataset.revision, status: "measured" }, blackBacking])
      .mockImplementation(() => new Promise((resolve) => { finishRefresh = resolve; }));
    vi.mocked(materialApi.listLuminaBoxMaterialFits).mockResolvedValue([{ ...gradientRun, dataset_id: dataset.dataset_id,
      dataset_revision: dataset.revision, fit_mode: "backing_material" }]);
    vi.mocked(materialApi.loadLuminaBoxMaterialFitResult).mockResolvedValue({ status: "awaiting_opposite",
      selected_record_ids: Object.values(dataset.selected_capture_ids) });
    render(<LuminaBoxMaterialPanel />);
    await screen.findByText(translations.lumina_box_backing_awaiting.zh.replace("{name}", "KYNIX PETG Black"));
    await waitFor(() => expect(materialApi.listLuminaBoxBackingMaterials).toHaveBeenCalledTimes(2));
    await act(async () => { finishRefresh([{ ...whiteBacking, dataset_id: dataset.dataset_id, dataset_revision: dataset.revision }, blackBacking]); });
    expect(screen.getByText(translations.lumina_box_backing_saved.zh)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: translations.lumina_box_material_regenerate.zh })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "继续采集黑色耗材" })).not.toBeInTheDocument();
    expect(within(screen.getByTestId("box-material-result")).getByRole("button", { name: "查看耗材库" })).toBeInTheDocument();
    expect(materialApi.startLuminaBoxMaterialFit).not.toHaveBeenCalled();
  });

  it("does not use a ready model from another capture to complete an unfinished backing", async () => {
    dataset = separateWhiteBacking();
    useLuminaBoxMaterialNavigation.setState({ captureRequest: { datasetId: dataset.dataset_id, materialSymbol: "W" } });
    vi.mocked(materialApi.listLuminaBoxBackingMaterials).mockResolvedValue([{ ...whiteBacking, dataset_id: "other-white-capture" }, blackBacking]);
    vi.mocked(materialApi.listLuminaBoxMaterialFits).mockResolvedValue([{ ...gradientRun, dataset_id: dataset.dataset_id,
      dataset_revision: dataset.revision, fit_mode: "backing_material" }]);
    vi.mocked(materialApi.loadLuminaBoxMaterialFitResult).mockResolvedValue({ status: "awaiting_opposite",
      selected_record_ids: Object.values(dataset.selected_capture_ids) });
    render(<LuminaBoxMaterialPanel />);
    await screen.findByRole("button", { name: "继续采集黑色耗材" });
    expect(screen.queryByText(translations.lumina_box_backing_saved.zh)).not.toBeInTheDocument();
  });

  it("does not call changed backing readings ready before fitting them again", async () => {
    dataset = separateWhiteBacking();
    useLuminaBoxMaterialNavigation.setState({ captureRequest: { datasetId: dataset.dataset_id, materialSymbol: "W" } });
    vi.mocked(materialApi.listLuminaBoxBackingMaterials).mockResolvedValue([{ ...whiteBacking, dataset_id: dataset.dataset_id, dataset_revision: dataset.revision }, blackBacking]);
    vi.mocked(materialApi.listLuminaBoxMaterialFits).mockResolvedValue([{ ...gradientRun, dataset_id: dataset.dataset_id,
      dataset_revision: dataset.revision - 1, fit_mode: "backing_material" }]);
    vi.mocked(materialApi.loadLuminaBoxMaterialFitResult).mockResolvedValue({ status: "awaiting_opposite", selected_record_ids: ["older-reading"] });
    render(<LuminaBoxMaterialPanel />);
    await screen.findByText(translations.lumina_box_material_updated.zh);
    expect(screen.queryByText(translations.lumina_box_backing_saved.zh)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "返回耗材信息" })).not.toBeInTheDocument();
  });

  it("opens the legacy filament requested by the material library without changing other readings", async () => {
    dataset = { ...completeGradientDataset(), name: "KYNIX",
      materials: { R: "R", Y: "Y", B: "B", W: "W", K: "K", C: "C", M: "M", G: "G" } };
    useLuminaBoxMaterialNavigation.setState({ captureRequest: { datasetId: dataset.dataset_id, materialSymbol: "B" } });
    const originalCaptures = structuredClone(dataset.captures);
    const originalSelections = { ...dataset.selected_capture_ids };
    const otherReference = { ...reference, reference_id: "another-group", source_dataset_id: "different-dataset", white_name: "Other White" };
    vi.mocked(materialApi.listLuminaBoxBackingReferences).mockResolvedValue([otherReference, reference]);
    render(<LuminaBoxMaterialPanel />);
    await screen.findByTestId("box-material-measurements");
    expect(screen.getByRole("heading", { name: "PETG蓝色" })).toBeInTheDocument();
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
    expect(screen.getByTestId("box-material-bound-backings")).toHaveTextContent("KYNIX PETG White");
    expect(screen.getByTestId("box-material-bound-backings")).not.toHaveTextContent("Other White");
    fireEvent.click(screen.getByRole("button", { name: "连接 Lumina Box" }));
    expect(screen.getByRole("button", { name: "查看耗材库" })).toBeInTheDocument();
    expect(screen.getByTestId("lumina-box-progress-bar")).toHaveTextContent("14 / 14");
    expect(screen.getByTestId("box-material-cell-B:W:0.08")).toHaveTextContent("10.00");
    expect(dataset.captures).toEqual(originalCaptures);
    expect(dataset.selected_capture_ids).toEqual(originalSelections);
    expect(captureApi.saveBackedGradientCapture).not.toHaveBeenCalled();
    expect(useLuminaBoxBackedGradientSerialStore.getState().disconnect).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "手动输入" }));
    ["20", "10", "3"].forEach((value, index) => fireEvent.change(screen.getByLabelText(["X", "Y", "Z"][index]), { target: { value } }));
    fireEvent.click(screen.getByRole("button", { name: "保存读数" }));
    await waitFor(() => expect(captureApi.saveBackedGradientCapture).toHaveBeenCalledWith(dataset.dataset_id,
      expect.objectContaining({ material_symbol: "B", backing: "W", overlay_mm: .08 })));
  });

  it("has no backup, restore, import, export, or more controls in either capture or material creation", async () => {
    const { container } = render(<LuminaBoxMaterialPanel />);
    await screen.findByTestId("box-material-measurements");
    expect(screen.queryByText(/更多|备份|导入|导出/)).not.toBeInTheDocument();
    expect(container.querySelector("input[type=file]")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "放弃本次采集，返回耗材设置" }));
    expect(screen.queryByText(/更多|备份|导入|导出/)).not.toBeInTheDocument();
    expect(container.querySelector("input[type=file]")).toBeNull();
    expect(screen.getByRole("combobox", { name: "白色背板" })).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "黑色背板" })).toBeInTheDocument();
  });

  it.each(["W", "K"] as const)("measures %s on seven opposite-color samples and its own pure sample only once", async (role) => {
    dataset = { ...gradientDataset(), workflow: { kind: "backing_material", material_symbol: role,
      backing_material_id: role === "W" ? whiteBacking.material_id : blackBacking.material_id,
      opposite_material_id: role === "W" ? blackBacking.material_id : whiteBacking.material_id } };
    useLuminaBoxMaterialNavigation.setState({ captureRequest: { datasetId: dataset.dataset_id, materialSymbol: role } });
    render(<LuminaBoxMaterialPanel />);
    await screen.findByTestId("box-material-measurements");
    expect(screen.getByTestId("lumina-box-progress-bar")).toHaveTextContent("0 / 8");
    expect(screen.getAllByRole("button", { name: role === "W" ? "3.00 mm 纯白参考片" : "3.00 mm 纯黑参考片" })).toHaveLength(1);
    expect(screen.queryByRole("button", { name: role === "W" ? "3.00 mm 纯黑参考片" : "3.00 mm 纯白参考片" })).not.toBeInTheDocument();
    expect(within(screen.getByTestId("box-material-measurements")).getAllByRole("button")).toHaveLength(7);
    expect(screen.getByTestId("box-material-current-sample")).toHaveTextContent(role === "W" ? "黑底" : "白底");
  });

  it("changes backing on the same connection and keeps zero and above-100 readings", async () => {
    render(<LuminaBoxMaterialPanel />);
    await screen.findByTestId("box-material-measurements");
    fireEvent.click(screen.getByRole("button", { name: "连接 Lumina Box" }));
    expect(receiver).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "黑底 0.24 mm" }));
    fireEvent.click(screen.getByRole("button", { name: "手动输入" }));
    ["0", "103.25", "2.5"].forEach((value, index) => fireEvent.change(screen.getByLabelText(["X", "Y", "Z"][index]), { target: { value } }));
    fireEvent.click(screen.getByRole("button", { name: "保存读数" }));
    await waitFor(() => expect(captureApi.saveBackedGradientCapture).toHaveBeenCalled());
    expect(captureApi.saveBackedGradientCapture).toHaveBeenCalledWith(dataset.dataset_id, expect.objectContaining({ material_symbol: "R", backing: "K", overlay_mm: .24, reflectance_percent_xyz: [0, 103.25, 2.5] }));
    expect(useLuminaBoxBackedGradientSerialStore.getState().connect).toHaveBeenCalledOnce();
    expect(useLuminaBoxBackedGradientSerialStore.getState().disconnect).not.toHaveBeenCalled();
  });

  it("marks generated results outdated when a measurement changes", async () => {
    const run = { ...gradientRun, dataset_id: dataset.dataset_id, dataset_revision: dataset.revision - 1, fit_mode: "material" as const, material_symbol: "R" as const, reference_id: reference.reference_id };
    vi.mocked(materialApi.listLuminaBoxMaterialFits).mockResolvedValue([run]);
    vi.mocked(materialApi.loadLuminaBoxMaterialFitResult).mockResolvedValue({ status: "complete", selected_record_ids: ["older-reading"] });
    render(<LuminaBoxMaterialPanel />);
    await screen.findByText(translations.lumina_box_material_updated.zh);
    expect(screen.queryByRole("button", { name: "保存到耗材库" })).not.toBeInTheDocument();
  });

  it("keeps a material result usable when only another material's readings changed", async () => {
    dataset = completeGradientDataset();
    const ownIds = dataset.captures.filter((record) => record.material_symbol === "R" && record.sample_role === "coated").map((record) => record.record_id);
    vi.mocked(materialApi.listLuminaBoxMaterialFits).mockResolvedValue([{ ...gradientRun, dataset_id: dataset.dataset_id, dataset_revision: dataset.revision - 1,
      fit_mode: "material", material_symbol: "R", reference_id: reference.reference_id }]);
    vi.mocked(materialApi.loadLuminaBoxMaterialFitResult).mockResolvedValue({ status: "complete", selected_record_ids: ownIds });
    render(<LuminaBoxMaterialPanel />);
    await screen.findByRole("button", { name: "保存到耗材库" });
    expect(screen.queryByText(translations.lumina_box_material_updated.zh)).not.toBeInTheDocument();
  });

  it.each([true, false])("updates an existing profile only after confirmation: %s", async (confirmed) => {
    vi.spyOn(window, "confirm").mockReturnValue(confirmed);
    vi.mocked(materialApi.saveLuminaBoxMaterialArchive).mockRejectedValueOnce({ response: { status: 409 } });
    vi.mocked(materialApi.listLuminaBoxMaterialFits).mockResolvedValue([{ ...gradientRun,
      dataset_id: dataset.dataset_id, dataset_revision: dataset.revision, fit_mode: "material",
      material_symbol: "R", reference_id: reference.reference_id }]);
    render(<LuminaBoxMaterialPanel />);
    await screen.findByRole("button", { name: "保存到耗材库" });
    expect(materialApi.loadLuminaBoxMaterialFitResult).toHaveBeenCalledWith(gradientRun.fit_id);
    fireEvent.click(within(screen.getByTestId("box-material-result")).getByRole("button", { name: "保存到耗材库" }));
    await waitFor(() => expect(window.confirm).toHaveBeenCalledOnce());
    if (confirmed) {
      await screen.findByText("已保存到耗材库");
      expect(materialApi.saveLuminaBoxMaterialArchive).toHaveBeenLastCalledWith(gradientRun.fit_id, expect.objectContaining({ overwrite: true }));
    } else expect(materialApi.saveLuminaBoxMaterialArchive).toHaveBeenCalledOnce();
  });
});

it("offers separate bilingual bright-white confirmations for fitting and saving a profile", async () => {
  const detail = { code: "box_bare_white_above_reference", reflectance_percent_xyz: [122.9, 122.78, 132.41], confirmation_token: "d".repeat(64) };
  const error = { response: { status: 422, data: { detail } } };
  vi.mocked(materialApi.startLuminaBoxMaterialFit).mockRejectedValueOnce(error);
  vi.mocked(materialApi.saveLuminaBoxMaterialArchive).mockRejectedValueOnce(error);
  render(<LuminaBoxMaterialPanel />);
  await waitFor(() => expect(screen.getByRole("button", { name: "生成耗材档案" })).not.toBeDisabled());
  fireEvent.click(screen.getByRole("button", { name: "生成耗材档案" }));
  const generate = await screen.findByRole("button", { name: translations.box_bare_white_confirm_fit.zh });
  expect(screen.getByText("X 122.90% · Y 122.78% · Z 132.41%")).toBeInTheDocument();
  fireEvent.click(generate);
  fireEvent.click(await screen.findByRole("button", { name: "保存到耗材库" }));
  fireEvent.click(await screen.findByRole("button", { name: translations.box_bare_white_confirm_archive.zh }));
  await screen.findByText("已保存到耗材库");
  expect(materialApi.startLuminaBoxMaterialFit).toHaveBeenCalledTimes(2);
  expect(materialApi.saveLuminaBoxMaterialArchive).toHaveBeenLastCalledWith(gradientRun.fit_id, expect.objectContaining({
    overwrite: false, white_confirmations: [detail.confirmation_token],
  }));
  expect(translations.box_bare_white_confirm_archive.en).toMatch(/save/i);
  expect(translations.box_bare_white_confirm_fit.en).toMatch(/generate/i);
});

it("shows a manual capture warning instead of a storage error and resends the original measurement", async () => {
  const detail = { code: "box_reflectance_out_of_range", reflectance_percent_xyz: [120, 97, 98] };
  vi.mocked(captureApi.saveBackedGradientCapture).mockRejectedValueOnce({ response: { status: 422, data: { detail } } });
  render(<LuminaBoxMaterialPanel />);
  await screen.findByTestId("box-material-measurements");
  fireEvent.click(screen.getByRole("button", { name: "手动输入" }));
  ["120", "97", "98"].forEach((value, index) => fireEvent.change(screen.getByLabelText(["X", "Y", "Z"][index]), { target: { value } }));
  fireEvent.click(screen.getByRole("button", { name: "保存读数" }));
  const confirm = await screen.findByRole("button", { name: translations.box_reflectance_confirm_anomaly.zh });
  expect(screen.queryByText(translations.lumina_box_material_pending_save.zh)).not.toBeInTheDocument();
  const [, original] = vi.mocked(captureApi.saveBackedGradientCapture).mock.calls[0];
  fireEvent.click(confirm);
  await waitFor(() => expect(screen.queryByText(translations.box_reflectance_confirm_anomaly.zh)).not.toBeInTheDocument());
  expect(captureApi.saveBackedGradientCapture).toHaveBeenLastCalledWith(dataset.dataset_id, { ...original, allow_anomalous_reference: true });
});
