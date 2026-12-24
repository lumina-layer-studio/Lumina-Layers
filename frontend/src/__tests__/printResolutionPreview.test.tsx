import { act, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { usePrintSimulation } from "../hooks/usePrintSimulation";
import { ModelingMode } from "../api/types";
import ColorPreview2D from "../components/sections/ColorPreview2D";
import { I18nProvider } from "../i18n/context";
import { DEFAULT_STATE, useConverterStore } from "../stores/converter";
import { usePrintResolutionPreviewStore } from "../stores/printResolutionPreviewStore";
import { DEFAULT_SETTINGS, useSettingsStore } from "../stores/settingsStore";
import { useVectorizerStore } from "../stores/vectorizerStore";
import { useWidgetStore } from "../stores/widgetStore";
import {
  buildPrintSimulationPlan,
  defaultFirstLayerLineWidthMm,
  estimatePrintResolution,
  normalizeNozzleSizeMm,
  renderPrintSimulationToContext,
  resolvePrintPreviewProcess,
} from "../utils/printResolutionPreview";

function fillRgba(
  width: number,
  height: number,
  rgb: readonly [number, number, number],
): Uint8ClampedArray {
  const rgba = new Uint8ClampedArray(width * height * 4);
  for (let i = 0; i < width * height; i += 1) {
    const i4 = i * 4;
    rgba[i4] = rgb[0];
    rgba[i4 + 1] = rgb[1];
    rgba[i4 + 2] = rgb[2];
    rgba[i4 + 3] = 255;
  }
  return rgba;
}

function paintRect(
  rgba: Uint8ClampedArray,
  width: number,
  x0: number,
  y0: number,
  x1: number,
  y1: number,
  rgb: readonly [number, number, number],
) {
  for (let y = y0; y < y1; y += 1) {
    for (let x = x0; x < x1; x += 1) {
      const i4 = (y * width + x) * 4;
      rgba[i4] = rgb[0];
      rgba[i4 + 1] = rgb[1];
      rgba[i4 + 2] = rgb[2];
      rgba[i4 + 3] = 255;
    }
  }
}

function pointInRing(ring: Float32Array, x: number, y: number): boolean {
  const n = ring.length >> 1;
  let inside = false;
  for (let i = 0, j = n - 1; i < n; j = i, i += 1) {
    const xi = ring[i * 2];
    const yi = ring[i * 2 + 1];
    const xj = ring[j * 2];
    const yj = ring[j * 2 + 1];
    const intersect =
      yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi + 1e-12) + xi;
    if (intersect) inside = !inside;
  }
  return inside;
}

function layerContains(
  rings: readonly Float32Array[],
  x: number,
  y: number,
): boolean {
  let inside = false;
  for (const ring of rings) {
    if (pointInRing(ring, x, y)) inside = !inside;
  }
  return inside;
}

describe("printResolutionPreview physical estimate and vector simulation", () => {
  it("normalizes nozzle diameters and computes Arachne feature limits", () => {
    expect(normalizeNozzleSizeMm("0.2 mm")).toBe(0.2);
    expect(normalizeNozzleSizeMm("0.4mm")).toBe(0.4);
    expect(normalizeNozzleSizeMm(null)).toBe(0.4);
    expect(defaultFirstLayerLineWidthMm(0.2)).toBe(0.22);
    expect(defaultFirstLayerLineWidthMm(0.4)).toBe(0.42);

    const est04 = estimatePrintResolution({
      nozzleSizeMm: 0.4,
      targetWidthMm: 40,
      targetHeightMm: 40,
      modelingMode: "high-fidelity",
      arachneEnabled: true,
    });
    expect(est04.effective_min_feature_mm).toBe(0.24);
    expect(est04.effective_min_dot_mm).toBe(0.42);
    expect(est04.arachne_min_bead_width_mm).toBe(0.357);
    expect(est04.printable_grid_px).toEqual([167, 167]);
    expect(est04.detail_retention_level).toBe("low");
    expect(est04.recommendation).toMatchObject({
      is_small_format: true,
      should_recommend_vector: true,
      supports_both_modes: true,
      recommended_mode: "vector",
      suggest_finer_nozzle: true,
      reason_code: "small_format_prefer_vector",
    });

    const est02 = estimatePrintResolution({
      nozzleSizeMm: 0.2,
      targetWidthMm: 40,
      targetHeightMm: 40,
      modelingMode: "high-fidelity",
      arachneEnabled: true,
    });
    expect(est02.effective_min_feature_mm).toBe(0.12);
    expect(est02.effective_min_dot_mm).toBe(0.22);
    expect(est02.printable_grid_px).toEqual([333, 333]);
    expect(est02.detail_retention_level).toBe("high");

    const estLarge = estimatePrintResolution({
      nozzleSizeMm: 0.4,
      targetWidthMm: 120,
      targetHeightMm: 120,
      modelingMode: "high-fidelity",
      arachneEnabled: true,
    });
    expect(estLarge.printable_grid_px[0]).toBeGreaterThan(est04.printable_grid_px[0]);
    expect(estLarge.recommendation.should_recommend_vector).toBe(false);

    const estFine = estimatePrintResolution({
      nozzleSizeMm: 0.4,
      targetWidthMm: 40,
      targetHeightMm: 40,
      modelingMode: "high-fidelity",
      arachneEnabled: true,
      minFeatureSizePct: 10,
    });
    expect(estFine.effective_min_feature_mm).toBe(0.096);
    expect(estFine.effective_min_feature_mm).toBeLessThan(est04.effective_min_feature_mm);

    const estClassic = estimatePrintResolution({
      nozzleSizeMm: 0.4,
      targetWidthMm: 40,
      targetHeightMm: 40,
      arachneEnabled: false,
    });
    expect(estClassic.effective_min_feature_mm).toBe(0.42);
  });

  it("applies custom 3MF template process overrides", () => {
    const fromTemplate = resolvePrintPreviewProcess({
      wall_generator: "arachne",
      initial_layer_line_width_mm: 0.42,
      min_feature_size_pct: 10,
      min_bead_width_pct: 85,
    });
    expect(fromTemplate.source).toBe("template");
    expect(fromTemplate.arachneEnabled).toBe(true);
    expect(fromTemplate.minFeatureSizePct).toBe(10);

    const fromClassic = resolvePrintPreviewProcess({
      wall_generator: "classic",
      initial_layer_line_width_mm: 0.45,
      min_feature_size_pct: 25,
      min_bead_width_pct: null,
    });
    expect(fromClassic.arachneEnabled).toBe(false);
    expect(fromClassic.wallGenerator).toBe("classic");

    const overridden = estimatePrintResolution({
      nozzleSizeMm: 0.4,
      targetWidthMm: 40,
      targetHeightMm: 40,
      arachneEnabled: fromTemplate.arachneEnabled,
      firstLayerLineWidthMm: fromTemplate.firstLayerLineWidthMm,
      minFeatureSizePct: fromTemplate.minFeatureSizePct,
      minBeadWidthPct: fromTemplate.minBeadWidthPct,
    });
    expect(overridden.min_feature_size_pct).toBe(10);
    expect(overridden.effective_min_feature_mm).toBe(0.096);

    const tinyFeature = resolvePrintPreviewProcess({
      wall_generator: "arachne",
      min_feature_size_pct: 1.0,
      min_bead_width_pct: 85,
    });
    expect(tinyFeature.minFeatureSizePct).toBe(5);
  });

  it("cancels obsolete worker jobs and caches only the current result", () => {
    const jobs: TestWorker[] = [];
    class TestWorker {
      constructor() { jobs.push(this); }
      postMessage = vi.fn();
      terminate = vi.fn();
      onmessage = vi.fn();
    }
    vi.stubGlobal("Worker", TestWorker);
    try {
      const data = fillRgba(2, 2, [255, 255, 255]);
      const context = { getImageData: () => ({ data }) } as unknown as CanvasRenderingContext2D;
      const args = {
        enabled: true, previewCanvasBuffer: { width: 2, height: 2, context },
        imageFile: null, originalUploadUrl: null, paletteHexes: [], paletteHexesKey: "",
        printEstimate: estimatePrintResolution({ targetWidthMm: 60, targetHeightMm: 10 }),
      };
      const { result, rerender, unmount } = renderHook((displayUrl: string) =>
        usePrintSimulation({ ...args, displayUrl }), { initialProps: "first" });
      rerender("second");
      expect(jobs[0].terminate).toHaveBeenCalled();
      act(() => jobs[0].onmessage({ data: { widthMm: 12 } }));
      expect(result.current.plan).toBeNull();
      act(() => jobs[1].onmessage({ data: { widthMm: 60 } }));
      expect(result.current.plan?.widthMm).toBe(60);
      rerender("second");
      expect(jobs).toHaveLength(2);
      unmount();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("maps transparency onto the requested physical aspect ratio", () => {
    const rgba = new Uint8ClampedArray(400 * 40 * 4);
    paintRect(rgba, 400, 0, 0, 400, 20, [255, 255, 255]);
    const plan = buildPrintSimulationPlan(rgba, 400, 40, {
      targetWidthMm: 60, targetHeightMm: 10, modelingMode: "vector",
    });
    const ys = plan.footprintRingsMm[0].filter((_, i) => i % 2 === 1);
    expect(Math.max(...ys)).toBeCloseTo(5, 1);
  });

  it("rounds broad contours according to the minimum Arachne bead width", () => {
    const rgba = fillRgba(100, 100, [255, 255, 255]);
    paintRect(rgba, 100, 30, 30, 70, 70, [0, 0, 0]);
    const rings = (minBeadWidthPct: number, arachneEnabled: boolean) =>
      buildPrintSimulationPlan(rgba, 100, 100, {
        targetWidthMm: 20, targetHeightMm: 20, modelingMode: "vector",
        arachneEnabled, minBeadWidthPct, paletteHexes: ["#ffffff", "#000000"],
      }).layers[1].ringsMm;
    expect(rings(10, true)).not.toEqual(rings(100, true));
    expect(rings(10, false)).toEqual(rings(100, false));
  });

  it("builds cubic-bezier vector layers and keeps source pixels unchanged", () => {
    const w = 240;
    const h = 240;
    const rgba = fillRgba(w, h, [244, 244, 244]);
    paintRect(rgba, w, 60, 60, 180, 180, [36, 118, 212]);
    const snapshot = new Uint8ClampedArray(rgba);

    const plan = buildPrintSimulationPlan(rgba, w, h, {
      nozzleSizeMm: 0.4,
      targetWidthMm: 40,
      targetHeightMm: 40,
      modelingMode: "vector",
      arachneEnabled: true,
      paletteHexes: ["#f4f4f4", "#2476d4"],
    });

    expect(Array.from(rgba)).toEqual(Array.from(snapshot));
    expect(plan.layers.length).toBeGreaterThan(1);
    expect(plan.layers[0].isBaseFill).toBe(true);
    expect(plan.footprintRingsMm.length).toBeGreaterThan(0);
    expect(plan.layers.some((layer) => layer.colorHex === "#2476d4")).toBe(true);
    expect(plan.layers.every((layer) => layer.ringsMm.length > 0)).toBe(true);
    expect(layerContains(plan.layers.find((layer) => layer.colorHex === "#2476d4")!.ringsMm, 20, 20)).toBe(true);
  });

  it("snaps anti-aliased fringe pixels onto the palette without leftover gray labels", () => {
    const w = 160;
    const h = 160;
    const rgba = fillRgba(w, h, [244, 244, 244]);
    paintRect(rgba, w, 40, 40, 120, 120, [36, 118, 212]);
    for (let x = 40; x < 120; x += 1) {
      const i4 = (39 * w + x) * 4;
      rgba[i4] = 140;
      rgba[i4 + 1] = 181;
      rgba[i4 + 2] = 228;
    }

    const plan = buildPrintSimulationPlan(rgba, w, h, {
      nozzleSizeMm: 0.4,
      targetWidthMm: 40,
      targetHeightMm: 40,
      modelingMode: ModelingMode.VECTOR,
      arachneEnabled: true,
      paletteHexes: ["#f4f4f4", "#2476d4"],
    });
    const colors = new Set(plan.layers.map((layer) => layer.colorHex));
    expect(colors.has("#2476d4")).toBe(true);
    expect(colors.has("#f4f4f4")).toBe(true);
    expect([...colors].every((hex) => hex === "#2476d4" || hex === "#f4f4f4")).toBe(true);
  });

  it("keeps a tighter printable gap under 0.2 mm than under 0.4 mm", () => {
    const w = 480;
    const h = 480;
    const rgba = fillRgba(w, h, [240, 240, 240]);
    for (const y of [234, 235, 236, 237, 240, 241, 242, 243]) {
      paintRect(rgba, w, 80, y, 400, y + 1, [24, 24, 24]);
    }

    const plan04 = buildPrintSimulationPlan(rgba, w, h, {
      nozzleSizeMm: 0.4,
      targetWidthMm: 40,
      targetHeightMm: 40,
      modelingMode: "high-fidelity",
      arachneEnabled: true,
      paletteHexes: ["#f0f0f0", "#181818"],
    });
    const plan02 = buildPrintSimulationPlan(rgba, w, h, {
      nozzleSizeMm: 0.2,
      targetWidthMm: 40,
      targetHeightMm: 40,
      modelingMode: "high-fidelity",
      arachneEnabled: true,
      paletteHexes: ["#f0f0f0", "#181818"],
    });

    const dark04 = plan04.layers.find((layer) => layer.colorHex === "#181818");
    const dark02 = plan02.layers.find((layer) => layer.colorHex === "#181818");
    expect(dark04).toBeTruthy();
    expect(dark02).toBeTruthy();
    const gapX = 20;
    const gapY = 19.85;
    expect(layerContains(dark02!.ringsMm, gapX, gapY)).toBe(false);
    expect(
      layerContains(dark04!.ringsMm, gapX, gapY) ||
        dark04!.ringsMm.length <= dark02!.ringsMm.length,
    ).toBe(true);
  });

  it("renders with even-odd clip and fill on Canvas2D", () => {
    const w = 120;
    const h = 120;
    const rgba = fillRgba(w, h, [244, 244, 244]);
    paintRect(rgba, w, 30, 30, 90, 90, [36, 118, 212]);
    const plan = buildPrintSimulationPlan(rgba, w, h, {
      nozzleSizeMm: 0.4,
      targetWidthMm: 40,
      targetHeightMm: 40,
      modelingMode: "vector",
      paletteHexes: ["#f4f4f4", "#2476d4"],
    });

    const ctx = {
      save: vi.fn(),
      restore: vi.fn(),
      translate: vi.fn(),
      scale: vi.fn(),
      clip: vi.fn(),
      fill: vi.fn(),
      beginPath: vi.fn(),
      moveTo: vi.fn(),
      bezierCurveTo: vi.fn(),
      closePath: vi.fn(),
      fillStyle: "",
    } as unknown as CanvasRenderingContext2D;

    renderPrintSimulationToContext(ctx, plan, {
      destX: 10,
      destY: 12,
      destWidth: 200,
      destHeight: 200,
    });

    expect(ctx.save).toHaveBeenCalled();
    expect(ctx.translate).toHaveBeenCalledWith(10, 12);
    expect(ctx.clip).toHaveBeenCalled();
    expect(ctx.fill).toHaveBeenCalled();
    const fillCalls = (ctx.fill as unknown as ReturnType<typeof vi.fn>).mock.calls;
    expect(fillCalls.some((call) => call[1] === "evenodd" || call[0] === "evenodd")).toBe(true);
    expect(ctx.restore).toHaveBeenCalled();
  });

  it("keeps marching-squares saddle contours from filling the opposite empty quadrants", () => {
    const w = 160;
    const h = 160;
    const rgba = new Uint8ClampedArray(w * h * 4);
    for (let y = 0; y < h; y += 1) {
      for (let x = 0; x < w; x += 1) {
        const inTopLeft = x >= 24 && x <= 80 && y >= 24 && y <= 80;
        const inBotRight = x >= 80 && x <= 136 && y >= 80 && y <= 136;
        const i = (y * w + x) * 4;
        if (inTopLeft || inBotRight) {
          rgba[i] = 40;
          rgba[i + 1] = 20;
          rgba[i + 2] = 45;
          rgba[i + 3] = 255;
        }
      }
    }

    const plan = buildPrintSimulationPlan(rgba, w, h, {
      nozzleSizeMm: 0.4,
      targetWidthMm: 40,
      targetHeightMm: 40,
      modelingMode: ModelingMode.VECTOR,
      arachneEnabled: true,
    });
    const dark = plan.layers.find((layer) => layer.colorHex !== "#000000" && !layer.isBaseFill)
      ?? plan.layers[plan.layers.length - 1];
    expect(layerContains(dark.ringsMm, 8.75, 31.25)).toBe(false);
    expect(layerContains(dark.ringsMm, 31.25, 8.75)).toBe(false);
  });

  it("uses the same vector path in pixel mode", () => {
    const w = 80;
    const h = 80;
    const rgba = fillRgba(w, h, [250, 250, 250]);
    paintRect(rgba, w, 20, 20, 60, 60, [20, 20, 20]);
    const plan = buildPrintSimulationPlan(rgba, w, h, {
      nozzleSizeMm: 0.4,
      targetWidthMm: 40,
      targetHeightMm: 40,
      modelingMode: "pixel",
      arachneEnabled: true,
      paletteHexes: ["#fafafa", "#141414"],
    });
    expect(plan.layers.length).toBeGreaterThan(0);
    expect(plan.layers.every((layer) => layer.ringsMm.length > 0)).toBe(true);
  });
});

describe("ColorPreview2D print-resolution toolbar & small-format recommendation UI", () => {
  const OriginalImage = globalThis.Image;
  const originalConverterState = useConverterStore.getState();
  const originalSettingsState = useSettingsStore.getState();

  beforeEach(() => {
    usePrintResolutionPreviewStore.getState().resetPrintResolutionPreviewUi();
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb: FrameRequestCallback) => {
      cb(0);
      return 1;
    });
    vi.spyOn(window, "cancelAnimationFrame").mockImplementation(() => {});
    useSettingsStore.setState({ ...DEFAULT_SETTINGS, language: "zh", nozzleSize: "0.4" });

    class ImmediateTestImage {
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      crossOrigin = "";
      naturalWidth = 80;
      naturalHeight = 80;
      width = 80;
      height = 80;
      private _src = "";
      get src() {
        return this._src;
      }
      set src(value: string) {
        this._src = value;
      }
    }
    const imageInstances: ImmediateTestImage[] = [];
    class TrackedTestImage extends ImmediateTestImage {
      constructor() {
        super();
        imageInstances.push(this);
      }
    }
    (globalThis as unknown as { __testImages?: ImmediateTestImage[] }).__testImages =
      imageInstances;
    globalThis.Image = TrackedTestImage as unknown as typeof Image;

    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation((() => {
      const pixelData = new Uint8ClampedArray(80 * 80 * 4).fill(210);
      for (let i = 3; i < pixelData.length; i += 4) pixelData[i] = 255;
      return {
        canvas: document.createElement("canvas"),
        setTransform: vi.fn(),
        save: vi.fn(),
        restore: vi.fn(),
        translate: vi.fn(),
        scale: vi.fn(),
        clearRect: vi.fn(),
        drawImage: vi.fn(),
        getImageData: vi.fn(() => ({ data: pixelData, width: 80, height: 80 })),
        createImageData: vi.fn((w: number, h: number) => ({
          data: new Uint8ClampedArray(w * h * 4),
          width: w,
          height: h,
        })),
        putImageData: vi.fn(),
        beginPath: vi.fn(),
        moveTo: vi.fn(),
        lineTo: vi.fn(),
        bezierCurveTo: vi.fn(),
        closePath: vi.fn(),
        clip: vi.fn(),
        fill: vi.fn(),
        stroke: vi.fn(),
      } as unknown as CanvasRenderingContext2D;
    }) as unknown as typeof HTMLCanvasElement.prototype.getContext);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    globalThis.Image = OriginalImage;
    useConverterStore.setState(originalConverterState, true);
    useSettingsStore.setState(originalSettingsState);
    usePrintResolutionPreviewStore.getState().resetPrintResolutionPreviewUi();
  });

  it("toggles Design vs Print Preview, updates physical readout live across nozzle & size, and handles SVG/bitmap vector actions", async () => {
    const svgFile = new File(["<svg viewBox='0 0 10 10'></svg>"], "badge.svg", {
      type: "image/svg+xml",
    });

    useConverterStore.setState({
      ...DEFAULT_STATE,
      imageFile: svgFile,
      previewBaseImageUrl: "/preview-badge.png",
      previewImageUrl: "/preview-badge.png",
      previewPixelWidth: 80,
      previewPixelHeight: 80,
      target_width_mm: 40,
      target_height_mm: 40,
      modeling_mode: ModelingMode.HIGH_FIDELITY,
      sessionId: "sess-small-40",
      fetchLayerImages: vi.fn(async () => {}),
    });

    render(
      <I18nProvider>
        <ColorPreview2D />
      </I18nProvider>,
    );

    const previewSurface = screen.getByTestId("color-preview-2d-container");
    Object.defineProperty(previewSurface, "clientWidth", { configurable: true, value: 320 });
    Object.defineProperty(previewSurface, "clientHeight", { configurable: true, value: 320 });
    vi.spyOn(previewSurface, "getBoundingClientRect").mockReturnValue({
      x: 0,
      y: 0,
      left: 0,
      top: 0,
      right: 320,
      bottom: 320,
      width: 320,
      height: 320,
      toJSON: () => ({}),
    });

    act(() => {
      fireEvent(window, new Event("resize"));
      const imgs =
        (globalThis as unknown as { __testImages?: Array<{ onload: (() => void) | null }> })
          .__testImages ?? [];
      for (const img of imgs) {
        img.onload?.();
      }
    });

    const designBtn = screen.getByTestId("color-preview-2d-view-design");
    const printBtn = screen.getByTestId("color-preview-2d-view-print");
    const readout = screen.getByTestId("color-preview-2d-physical-readout");
    const printCanvas = screen.getByTestId("print-resolution-preview-canvas");

    expect(designBtn.getAttribute("aria-pressed")).toBe("true");
    expect(printBtn.getAttribute("aria-pressed")).toBe("false");
    expect(readout.textContent).toContain("0.4 mm 喷嘴");
    expect(readout.textContent).toContain("~0.24 mm");
    expect(readout.textContent).toContain("40×40 mm");
    expect(readout.textContent).toContain("当前按默认工艺参数模拟");
    expect(printCanvas.classList.contains("hidden")).toBe(true);

    expect(screen.getByTestId("color-preview-2d-small-format-banner")).toBeTruthy();

    fireEvent.click(printBtn);
    expect(printBtn.getAttribute("aria-pressed")).toBe("true");
    expect(printCanvas.classList.contains("hidden")).toBe(false);
    expect(printCanvas.getAttribute("data-active")).toBe("true");
    expect(printCanvas.getAttribute("data-render-mode")).toBe("vector-bezier");
    expect((printCanvas as HTMLCanvasElement).width).toBe(320);
    expect((printCanvas as HTMLCanvasElement).height).toBe(320);

    fireEvent.click(screen.getByTestId("color-preview-2d-nozzle-0.2"));
    expect(readout.textContent).toContain("0.2 mm 喷嘴");
    expect(readout.textContent).toContain("~0.12 mm");

    act(() => {
      useConverterStore.setState({ target_width_mm: 120, target_height_mm: 120 });
    });
    expect(readout.textContent).toContain("120×120 mm");
    expect(screen.queryByTestId("color-preview-2d-small-format-banner")).toBeNull();

    act(() => {
      useConverterStore.setState({ target_width_mm: 40, target_height_mm: 40 });
    });
    fireEvent.click(screen.getByTestId("color-preview-2d-recommend-vector-action"));
    expect(useConverterStore.getState().modeling_mode).toBe(ModelingMode.VECTOR);

    const pngFile = new File(["png"], "anime.png", { type: "image/png" });
    act(() => {
      useConverterStore.setState({
        imageFile: pngFile,
        modeling_mode: ModelingMode.HIGH_FIDELITY,
        sessionId: "sess-bitmap-40",
      });
    });
    const vectorActionBtn = screen.getByTestId("color-preview-2d-recommend-vector-action");
    expect(vectorActionBtn.textContent).toBe("转为矢量");
    fireEvent.click(vectorActionBtn);
    expect(useVectorizerStore.getState().imageFile).toBe(pngFile);
    expect(useWidgetStore.getState().activeTab).toBe("vectorizer");
    expect(useConverterStore.getState().imageFile).toBe(pngFile);

    fireEvent.click(screen.getByTestId("color-preview-2d-small-format-dismiss"));
    expect(screen.queryByTestId("color-preview-2d-small-format-banner")).toBeNull();

    act(() => {
      useConverterStore.setState({ previewBaseImageUrl: null, previewImageUrl: null });
    });
    expect(screen.queryByTestId("color-preview-2d-toolbar")).toBeNull();
  });

  it("hides print-preview entry and small-format tips when the setting is off", () => {
    useConverterStore.setState({
      ...DEFAULT_STATE,
      imageFile: new File(["png"], "anime.png", { type: "image/png" }),
      previewBaseImageUrl: "/preview-badge.png",
      previewImageUrl: "/preview-badge.png",
      previewPixelWidth: 80,
      previewPixelHeight: 80,
      target_width_mm: 40,
      target_height_mm: 40,
      modeling_mode: ModelingMode.HIGH_FIDELITY,
      sessionId: "sess-print-off",
      fetchLayerImages: vi.fn(async () => {}),
    });
    useSettingsStore.setState({ enablePrintResolutionPreview: false });

    render(
      <I18nProvider>
        <ColorPreview2D />
      </I18nProvider>,
    );

    expect(screen.queryByTestId("color-preview-2d-toolbar")).toBeNull();
    expect(screen.queryByTestId("color-preview-2d-view-print")).toBeNull();
    expect(screen.queryByTestId("color-preview-2d-small-format-banner")).toBeNull();
  });
});
