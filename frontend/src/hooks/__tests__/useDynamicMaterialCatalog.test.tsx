import { AxiosError } from "axios";
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import * as api from "../../api/materialCache";
import { useConverterStore } from "../../stores/converter";
import { converterSourceKey } from "../../stores/converter/project";
import { useDynamicMaterialCatalog } from "../useDynamicMaterialCatalog";

const original = useConverterStore.getState();
const settle = () => act(async () => { await vi.advanceTimersByTimeAsync(550); });

beforeEach(() => {
  vi.useFakeTimers();
  useConverterStore.setState({
    source_version: "material", materialDynamicLayerCountEnabled: true,
    selectedMaterialDirNames: ["brand/red", "brand/white"], materialBackingMaterialDirName: "brand/white",
    materialLayerHeightMm: 0.08, materialMinLayerCount: 5, materialMaxLayerCount: 10, imageFile: null,
  });
});

afterEach(() => {
  cleanup();
  useConverterStore.setState(original, true);
  vi.restoreAllMocks();
  vi.useRealTimers();
});

it("prepares before an image is opened and ignores edits unrelated to the catalog", async () => {
  const prepare = vi.spyOn(api, "prepareDynamicMaterialCatalog").mockResolvedValue();
  const { rerender } = renderHook(({ enabled }) => useDynamicMaterialCatalog(enabled), { initialProps: { enabled: false } });
  await settle();
  expect(prepare).not.toHaveBeenCalled();
  rerender({ enabled: true });
  await settle();
  expect(prepare).toHaveBeenCalledExactlyOnceWith({
    materialDirectoryNames: ["brand/red", "brand/white"], backingMaterialIndex: 1,
    layerHeightMm: 0.08, minLayers: 5, maxLayers: 10, projectMaterials: null,
  }, expect.any(AbortSignal));
  act(() => { useConverterStore.setState({ target_width_mm: 210 }); });
  await settle();
  expect(prepare).toHaveBeenCalledTimes(1);
  act(() => { useConverterStore.setState({ materialDynamicLayerCountEnabled: false, materialMaxLayerCount: 7 }); });
  await settle();
  expect(prepare).toHaveBeenCalledTimes(1);
});

it("prepares the latest pending palette with its project archive after an earlier request fails", async () => {
  let rejectFirst!: (reason: Error) => void;
  const prepare = vi.spyOn(api, "prepareDynamicMaterialCatalog").mockResolvedValue()
    .mockImplementationOnce(() => new Promise<void>((_, reject) => { rejectFirst = reject; }));
  renderHook(() => useDynamicMaterialCatalog(true));
  await settle();
  act(() => { useConverterStore.setState({ materialMaxLayerCount: 8 }); });
  await settle();
  const archive = new File(["embedded"], "materials.zip");
  act(() => { useConverterStore.setState({
    materialMaxLayerCount: 7, projectMaterialArchiveFile: archive,
    projectSourceKey: converterSourceKey(useConverterStore.getState()),
  }); });
  await settle();
  expect(prepare).toHaveBeenCalledTimes(1);
  await act(async () => { rejectFirst(new Error("unavailable")); });
  expect(prepare).toHaveBeenCalledTimes(2);
  expect(prepare).toHaveBeenLastCalledWith(expect.objectContaining({ maxLayers: 7, projectMaterials: archive }), expect.any(AbortSignal));
});

const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

it.each([502, 503, 504, "network", "EOF", "fetch"])("retries %s once after a delay", async failure => {
  const error = typeof failure === "number" ? Object.assign(new AxiosError(), { response: { status: failure, headers: {} } })
    : failure === "network" ? new AxiosError("Network Error", "ERR_NETWORK")
    : failure === "fetch" ? new TypeError("Failed to fetch") : new Error("unexpected EOF");
  const prepare = vi.spyOn(api, "prepareDynamicMaterialCatalog")
    .mockRejectedValueOnce(error).mockResolvedValue();
  renderHook(() => useDynamicMaterialCatalog(true));
  await advance(500);
  await advance(399);
  expect(prepare).toHaveBeenCalledTimes(1);
  await advance(1);
  expect(prepare).toHaveBeenCalledTimes(2);
  await advance(2000);
  expect(prepare).toHaveBeenCalledTimes(2);
});

it.each([400, 422, 500, "abort", "canceled"])("settles without retrying %s", async failure => {
  const error = failure === "abort" ? new DOMException("aborted", "AbortError")
    : failure === "canceled" ? new AxiosError("unexpected EOF", "ERR_CANCELED")
    : Object.assign(new Error("unexpected EOF"), { response: { status: failure, headers: {} } });
  const prepare = vi.spyOn(api, "prepareDynamicMaterialCatalog").mockRejectedValue(error);
  renderHook(() => useDynamicMaterialCatalog(true));
  await advance(2000);
  expect(prepare).toHaveBeenCalledTimes(1);
});

it.each(["change", "unmount"])("cancels pending retry on %s", async action => {
  const prepare = vi.spyOn(api, "prepareDynamicMaterialCatalog")
    .mockRejectedValueOnce(new Error("unexpected EOF")).mockResolvedValue();
  const hook = renderHook(() => useDynamicMaterialCatalog(true));
  await advance(600);
  if (action === "unmount") hook.unmount();
  else act(() => { useConverterStore.setState({ materialMaxLayerCount: 8 }); });
  await advance(2000);
  expect(prepare.mock.calls.map(([s]) => s.maxLayers)).toEqual(action === "unmount" ? [10] : [10, 8]);
});

it("shares one warmup and one failed retry across equivalent subscribers", async () => {
  const prepare = vi.spyOn(api, "prepareDynamicMaterialCatalog").mockRejectedValue(new AxiosError("Connection reset", "ECONNRESET"));
  const first = renderHook(() => useDynamicMaterialCatalog(true));
  renderHook(() => useDynamicMaterialCatalog(true));
  await advance(500);
  expect(prepare).toHaveBeenCalledTimes(1);
  first.unmount();
  act(() => { useConverterStore.setState({ selectedMaterialDirNames: [...useConverterStore.getState().selectedMaterialDirNames] }); });
  await advance(2000);
  expect(prepare).toHaveBeenCalledTimes(2);
});

it("keeps an in-flight warmup alive until its final subscriber leaves", async () => {
  let finish!: () => void;
  const prepare = vi.spyOn(api, "prepareDynamicMaterialCatalog").mockImplementation(
    () => new Promise<void>(resolve => { finish = resolve; }),
  );
  const first = renderHook(() => useDynamicMaterialCatalog(true));
  await advance(500);
  const signal = prepare.mock.calls[0][1]!;
  const second = renderHook(() => useDynamicMaterialCatalog(true));
  first.unmount();
  await advance(500);
  expect(signal.aborted).toBe(false);
  expect(prepare).toHaveBeenCalledTimes(1);
  second.unmount();
  expect(signal.aborted).toBe(true);
  await act(async () => { finish(); });
  await advance(1000);
  expect(prepare).toHaveBeenCalledTimes(1);
});

it("keeps the embedded catalog while switching between separate and selected backing", async () => {
  const prepare = vi.spyOn(api, "prepareDynamicMaterialCatalog").mockResolvedValue();
  const archive = new File(["bundle"], "materials.zip");
  const selection = { selectedMaterialDirNames: ["Brand/Red", "Blue"], materialBackingMaterialDirName: "Backing/White" };
  useConverterStore.setState({ ...selection, projectMaterialArchiveFile: archive,
    projectSourceKey: converterSourceKey({ ...useConverterStore.getState(), ...selection }) });
  renderHook(() => useDynamicMaterialCatalog(true));
  await settle();
  expect(prepare).toHaveBeenLastCalledWith(expect.objectContaining({
    projectMaterials: archive, materialDirectoryNames: selection.selectedMaterialDirNames,
    backingMaterialIndex: 2, backingMaterialName: "Backing/White",
  }), expect.any(AbortSignal));
  act(() => { useConverterStore.setState({ materialBackingMaterialDirName: "Blue" }); });
  await settle();
  expect(prepare).toHaveBeenLastCalledWith(expect.objectContaining({
    projectMaterials: archive, materialDirectoryNames: selection.selectedMaterialDirNames, backingMaterialIndex: 1,
  }), expect.any(AbortSignal));
  expect(prepare.mock.calls.at(-1)?.[0].backingMaterialName).toBeUndefined();
});
