import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { rebuildRendererMock, convertPreview, getGlbStatus } = vi.hoisted(() => ({
  rebuildRendererMock: vi.fn(),
  convertPreview: vi.fn(),
  getGlbStatus: vi.fn(),
}));

vi.mock("../api/converter", async () => {
  const actual = await vi.importActual<typeof import("../api/converter")>(
    "../api/converter",
  );
  return {
    ...actual,
    convertPreview,
    getGlbStatus,
    rebuildVectorPreviewRenderer: rebuildRendererMock,
  };
});

vi.mock("../utils/clientLog", () => ({
  postClientLog: vi.fn(),
  summarizeErrorForLog: (error: unknown) => String(error),
  summarizeFileForLog: vi.fn(),
}));

import { ModelingMode } from "../api/types";
import { useVectorPreviewRenderer } from "../hooks/useVectorPreviewRenderer";
import { converterDocumentHistory, DEFAULT_STATE, useConverterStore } from "../stores/converter";
import { DEFAULT_SETTINGS, useSettingsStore } from "../stores/settingsStore";
const realSubmitPreview = useConverterStore.getState().submitPreview;
const realPollAsyncGlb = useConverterStore.getState()._pollAsyncGlb;

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function seedEligibleSession() {
  const pollAsyncGlb = vi.fn();
  const submitPreview = vi.fn();
  useConverterStore.setState({
    ...DEFAULT_STATE,
    imageFile: new File(["<svg/>"], "smooth.svg", {
      type: "image/svg+xml",
    }),
    modeling_mode: ModelingMode.VECTOR,
    sessionId: "vector-session",
    previewImageUrl: "/api/files/preview.png",
    previewBaseImageUrl: "/api/files/preview-clean.png",
    previewGlbUrl: "/api/files/current.glb",
    modelSurfaceEnabled: false,
    largeFormatEnabled: false,
    batchPreviewItems: [],
    _pollAsyncGlb: pollAsyncGlb,
    submitPreview,
  } as never);
  converterDocumentHistory.reset();
  useConverterStore.getState().setTargetWidthMm(useConverterStore.getState().target_width_mm + 1);
  return { pollAsyncGlb, submitPreview };
}

async function flushEffects(): Promise<void> {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

describe("useVectorPreviewRenderer", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    getGlbStatus.mockReset();
    rebuildRendererMock.mockResolvedValue({
      session_id: "vector-session",
      status: "pending",
      job_token: "renderer-token",
      glb_url: null,
      renderer: "segmented",
    });
    useConverterStore.setState({ ...DEFAULT_STATE } as never);
    useSettingsStore.setState({ ...DEFAULT_SETTINGS });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it.each([
    { initial: true, lostAck: false },
    { initial: false, lostAck: false },
    { initial: false, lostAck: true },
  ])("observes the first GLB after changing smooth=$initial in flight (lost acknowledgement: $lostAck)", async ({ initial, lostAck }) => {
    vi.useFakeTimers();
    const firstPreview = deferred<object>();
    convertPreview.mockReturnValueOnce(firstPreview.promise);
    const renderer = initial ? "segmented" : "vector_analytic";
    if (lostAck) {
      rebuildRendererMock.mockRejectedValueOnce(new Error("503 after accepting the rebuild"));
    } else {
      rebuildRendererMock.mockResolvedValueOnce({ session_id: "fresh-session", status: "pending", job_token: "first-rebuild" });
      getGlbStatus.mockResolvedValueOnce({
        session_id: "fresh-session", status: "ready", job_token: "before-toggle",
        glb_url: "/api/files/obsolete.glb", renderer,
      });
    }
    getGlbStatus.mockResolvedValueOnce({
      session_id: "fresh-session", status: "ready", job_token: "first-rebuild",
      glb_url: "/api/files/rebuilt.glb", renderer,
    });
    useConverterStore.setState({
      ...DEFAULT_STATE,
      imageFile: new File(["<svg/>"], "ring.svg", { type: "image/svg+xml" }),
      modeling_mode: ModelingMode.VECTOR, source_version: "legacy", lut_name: "fixture",
      submitPreview: realSubmitPreview, _pollAsyncGlb: realPollAsyncGlb,
      hydrateSelectionDocument: vi.fn(), fetchGradientGroups: vi.fn(),
    });
    useSettingsStore.setState({ enableSmoothVectorPreview: initial });
    renderHook(() => useVectorPreviewRenderer());
    const preview = useConverterStore.getState().submitPreview();
    expect(convertPreview.mock.calls[0][1].enable_smooth_vector_preview).toBe(initial);
    act(() => useSettingsStore.getState().setEnableSmoothVectorPreview(!initial));
    expect(rebuildRendererMock).not.toHaveBeenCalled();
    firstPreview.resolve({
      session_id: "fresh-session", preview_url: "/api/files/image", preview_glb_url: null,
    });
    await act(async () => { await preview; });
    expect(rebuildRendererMock).toHaveBeenCalledExactlyOnceWith("fresh-session", !initial);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(useConverterStore.getState().previewGlbRender).toEqual({
      url: "/api/files/rebuilt.glb", renderer, fallbackReason: null,
    });
  });

  it("switches renderer in place without rebuilding the preview session", async () => {
    const { pollAsyncGlb, submitPreview } = seedEligibleSession();
    const historyBefore = converterDocumentHistory.store.getState();
    expect(historyBefore.canUndo).toBe(true);
    renderHook(() => useVectorPreviewRenderer());

    act(() => {
      useSettingsStore.getState().setEnableSmoothVectorPreview(false);
    });
    await flushEffects();

    expect(rebuildRendererMock).toHaveBeenCalledWith("vector-session", false);
    expect(pollAsyncGlb).toHaveBeenCalledTimes(1);
    expect(submitPreview).not.toHaveBeenCalled();
    expect(useConverterStore.getState()).toMatchObject({
      sessionId: "vector-session",
      previewImageUrl: "/api/files/preview.png",
      previewBaseImageUrl: "/api/files/preview-clean.png",
      previewGlbUrl: "/api/files/current.glb",
    });
    expect(converterDocumentHistory.store.getState()).toMatchObject({ position: historyBefore.position, canUndo: true });
  });

  it("accepts only the final response during rapid on-off-on changes", async () => {
    const first = deferred<{
      session_id: string;
      status: "pending";
      job_token: string;
      glb_url: null;
      renderer: "segmented";
    }>();
    rebuildRendererMock
      .mockReturnValueOnce(first.promise)
      .mockResolvedValueOnce({
        session_id: "vector-session",
        status: "pending",
        job_token: "new-token",
        glb_url: null,
        renderer: "vector_analytic",
      });
    const { pollAsyncGlb } = seedEligibleSession();
    renderHook(() => useVectorPreviewRenderer());

    act(() => {
      useSettingsStore.getState().setEnableSmoothVectorPreview(false);
    });
    await flushEffects();
    act(() => {
      useSettingsStore.getState().setEnableSmoothVectorPreview(true);
    });
    await flushEffects();

    expect(rebuildRendererMock).toHaveBeenCalledTimes(1);
    expect(pollAsyncGlb).not.toHaveBeenCalled();

    first.resolve({
      session_id: "vector-session",
      status: "pending",
      job_token: "old-token",
      glb_url: null,
      renderer: "segmented",
    });
    await flushEffects();

    expect(rebuildRendererMock).toHaveBeenCalledTimes(2);
    expect(rebuildRendererMock).toHaveBeenLastCalledWith(
      "vector-session",
      true,
    );
    expect(pollAsyncGlb).toHaveBeenCalledTimes(1);
  });

  it("keeps the displayed GLB when the previous job answers during the next rebuild", async () => {
    vi.useFakeTimers();
    const oldStatus = deferred<object>();
    const newAck = deferred<object>();
    getGlbStatus.mockReturnValueOnce(oldStatus.promise);
    seedEligibleSession();
    useConverterStore.setState({ _pollAsyncGlb: realPollAsyncGlb });
    useConverterStore.getState()._pollAsyncGlb();
    await vi.advanceTimersByTimeAsync(500);
    expect(getGlbStatus).toHaveBeenCalledExactlyOnceWith("vector-session", expect.objectContaining({
      expectedJobToken: undefined,
      isCurrent: expect.any(Function),
    }));
    const { isCurrent } = getGlbStatus.mock.calls[0][1];
    expect(isCurrent()).toBe(true);

    rebuildRendererMock.mockReturnValueOnce(newAck.promise);
    const rebuild = useConverterStore.getState().rebuildVectorPreviewRenderer(true);
    await Promise.resolve();
    oldStatus.resolve({
      session_id: "vector-session", status: "ready", job_token: "old",
      renderer: "segmented", glb_url: "/api/files/late.glb",
    });
    await vi.advanceTimersByTimeAsync(0);
    const displayedBeforeAck = useConverterStore.getState().previewGlbUrl;
    getGlbStatus.mockResolvedValueOnce({
      session_id: "vector-session", status: "ready", job_token: "new",
      renderer: "vector_analytic", glb_url: "/api/files/new.glb",
    });
    newAck.resolve({ session_id: "vector-session", status: "pending", job_token: "new" });
    await rebuild;
    await vi.advanceTimersByTimeAsync(500);
    expect(isCurrent()).toBe(false);
    expect(getGlbStatus).toHaveBeenLastCalledWith("vector-session", expect.objectContaining({
      expectedJobToken: "new",
      isCurrent: expect.any(Function),
    }));
    expect(displayedBeforeAck).toBe("/api/files/current.glb");
    expect(useConverterStore.getState().previewGlbUrl).toBe("/api/files/new.glb");
  });

  it("keeps following a concurrent edit when the rebuild acknowledgement arrives later", async () => {
    vi.useFakeTimers();
    const ack = deferred<object>();
    rebuildRendererMock.mockReturnValueOnce(ack.promise);
    seedEligibleSession();
    useConverterStore.setState({ _pollAsyncGlb: realPollAsyncGlb });
    const rebuild = useConverterStore.getState().rebuildVectorPreviewRenderer(true);
    await Promise.resolve();

    // An edit scheduled its own job on the server while the renderer reply was in transit.
    useConverterStore.getState()._pollAsyncGlb();
    ack.resolve({ session_id: "vector-session", status: "pending", job_token: "renderer" });
    await rebuild;
    getGlbStatus.mockResolvedValueOnce({
      session_id: "vector-session", status: "ready", job_token: "edit",
      renderer: "vector_analytic", glb_url: "/api/files/edited.glb",
    });
    await vi.advanceTimersByTimeAsync(500);
    expect(useConverterStore.getState().previewGlbUrl).toBe("/api/files/edited.glb");
  });

  it("lets the current preview finish if a stale preference change is discarded", async () => {
    vi.useFakeTimers();
    seedEligibleSession();
    useConverterStore.setState({ _pollAsyncGlb: realPollAsyncGlb });
    useSettingsStore.setState({ enableSmoothVectorPreview: true });
    getGlbStatus.mockResolvedValueOnce({
      session_id: "vector-session", status: "ready", job_token: "current",
      renderer: "vector_analytic", glb_url: "/api/files/ready.glb",
    });
    useConverterStore.getState()._pollAsyncGlb();
    await useConverterStore.getState().rebuildVectorPreviewRenderer(false);
    await vi.advanceTimersByTimeAsync(500);
    expect(rebuildRendererMock).not.toHaveBeenCalled();
    expect(useConverterStore.getState().previewGlbUrl).toBe("/api/files/ready.glb");
  });

  it.each([
    ["no session", { sessionId: null }],
    ["raster", {
      imageFile: new File(["png"], "raster.png", { type: "image/png" }),
      modeling_mode: ModelingMode.HIGH_FIDELITY,
    }],
    ["model surface", { modelSurfaceEnabled: true }],
    ["large format", { largeFormatEnabled: true }],
    ["batch", { batchPreviewItems: [{ url: "/api/files/batch.png" }] }],
  ])("does not rebuild for %s state", async (_label, patch) => {
    seedEligibleSession();
    useConverterStore.setState(patch as never);
    renderHook(() => useVectorPreviewRenderer());

    act(() => {
      useSettingsStore.getState().setEnableSmoothVectorPreview(false);
    });
    await flushEffects();

    expect(rebuildRendererMock).not.toHaveBeenCalled();
  });
});
