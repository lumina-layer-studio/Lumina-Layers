import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LuminaBoxVirtualFace from "../components/LuminaBoxVirtualFace";
import { createLuminaBoxSerialStore } from "../stores/luminaBoxSerialStore";
import { drawBoxFrame, type PanelFrame } from "../api/luminaBoxPanel";
import {
  buildOledStatusSnapshot,
  getOledStatusSignature,
  OLED_CANVAS_HEIGHT,
  OLED_CANVAS_WIDTH,
  renderSimulatedOled,
} from "../utils/luminaBoxOledRenderer";

vi.mock("../i18n/context", () => ({ useI18n: () => ({ t: (key: string) => key, lang: "zh" }) }));
vi.mock("../api/luminaBoxPanel", async (original) => ({
  ...await original<typeof import("../api/luminaBoxPanel")>(),
  drawBoxFrame: vi.fn(),
}));

interface MockCtx {
  fillRect: ReturnType<typeof vi.fn>;
  fillText: ReturnType<typeof vi.fn>;
  beginPath: ReturnType<typeof vi.fn>;
  moveTo: ReturnType<typeof vi.fn>;
  lineTo: ReturnType<typeof vi.fn>;
  quadraticCurveTo: ReturnType<typeof vi.fn>;
  closePath: ReturnType<typeof vi.fn>;
  fill: ReturnType<typeof vi.fn>;
  save: ReturnType<typeof vi.fn>;
  restore: ReturnType<typeof vi.fn>;
  fillStyle: string;
  font: string;
  textAlign: string;
  textBaseline: string;
}

function makeMockCtx(): MockCtx {
  return {
    fillRect: vi.fn(),
    fillText: vi.fn(),
    beginPath: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    quadraticCurveTo: vi.fn(),
    closePath: vi.fn(),
    fill: vi.fn(),
    save: vi.fn(),
    restore: vi.fn(),
    fillStyle: "",
    font: "",
    textAlign: "left",
    textBaseline: "middle",
  };
}

const baseFrame: PanelFrame = {
  id: 1,
  boot: "d885ac5df138-12345678",
  rev: 1,
  loc: 0x0c01,
  cal: 3,
  busy: false,
  result: "view",
  pixels: "ff".repeat(1024),
};

let activeCtx: MockCtx;

beforeEach(() => {
  vi.useFakeTimers();
  vi.clearAllMocks();
  activeCtx = makeMockCtx();
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(
    (() => activeCtx) as unknown as typeof HTMLCanvasElement.prototype.getContext,
  );
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("HiDPI status & live telemetry OLED renderer", () => {
  it("renders offline, need-calibration, busy, and ready states cleanly without reading firmware menus", () => {
    expect(buildOledStatusSnapshot(null, null, false)).toMatchObject({
      kind: "offline",
      headerRight: "OFFLINE",
      line1Left: "Connect USB",
    });

    expect(buildOledStatusSnapshot({ ...baseFrame, cal: 1 }, null, false)).toMatchObject({
      kind: "need_cal",
      headerRight: "CAL",
      line2Left: "Run Black Cal",
      footerLeft: "W:OK K:--",
    });

    expect(buildOledStatusSnapshot({ ...baseFrame, busy: true }, null, false)).toMatchObject({
      kind: "busy",
      headerRight: "BUSY",
      line1Left: "Measuring...",
    });

    expect(buildOledStatusSnapshot(baseFrame, null, false)).toMatchObject({
      kind: "ready",
      headerRight: "READY",
      footerLeft: "W:OK K:OK",
    });
  });

  it("prefers calibrated reflectance percentage in live telemetry and falls back to raw XYZ + Lux", () => {
    const calibrated = buildOledStatusSnapshot({
      ...baseFrame,
      live: {
        seq: 1,
        at: 1000,
        ready: true,
        lights: "reflect",
        xyz: [169.3, 187.0, 119.4],
        reflectance_xyz: [98.4, 99.1, 97.6],
        lux: 2153.0,
      },
    }, null, true);
    expect(calibrated).toMatchObject({
      kind: "live",
      headerLeft: "LIVE R%",
      headerRight: "L2 ON",
      line1Left: "X 98.4%",
      line1Right: "Y 99.1%",
      line2Left: "Z 97.6%",
      line2Right: "L 2153.0",
    });

    const rawOnly = buildOledStatusSnapshot({
      ...baseFrame,
      live: { seq: 2, at: 1500, ready: true, lights: "reflect", xyz: [169.3, 187.0, 119.4], reflectance_xyz: null, lux: 2153.0 },
    }, null, true);
    expect(rawOnly).toMatchObject({
      kind: "live",
      headerLeft: "LIVE RAW",
      line1Left: "X 169.3",
      line1Right: "Y 187.0",
      line2Left: "Z 119.4",
    });
  });

  it("displays the latest boot-matched measurement when live telemetry is idle", () => {
    const snap = buildOledStatusSnapshot(baseFrame, {
      protocol: "lumina-box",
      version: 2,
      type: "measurement",
      measurement_id: `${baseFrame.boot}-7`,
      mode: "reflect",
      thickness_mm: 0.64,
      reflectance_xyz: [45.2, 52.8, 39.1],
    }, false);
    expect(snap).toMatchObject({
      kind: "measurement",
      headerLeft: "REFLECT %",
      headerRight: "0.64mm",
      line1Left: "X 45.2%",
      line1Right: "Y 52.8%",
      line2Left: "Z 39.1%",
      footerRight: "SAVED",
    });
  });

  it("paints onto a 1024x512 HiDPI canvas without invoking raw 128x64 drawBoxFrame and expires stale live frames", async () => {
    const store = createLuminaBoxSerialStore(() => null, { panelOnly: true });
    render(<LuminaBoxVirtualFace store={store} enabled onPress={() => true} />);
    const canvas = document.querySelector("canvas") as HTMLCanvasElement;
    expect(canvas.width).toBe(OLED_CANVAS_WIDTH);
    expect(canvas.height).toBe(OLED_CANVAS_HEIGHT);
    expect(drawBoxFrame).not.toHaveBeenCalled();

    act(() => {
      store.setState({
        status: "connected",
        panelFrame: {
          ...baseFrame,
          receivedAt: Date.now(),
          live: { seq: 10, at: 1000, ready: true, lights: "reflect", xyz: [12.3, 45.6, 78.9], reflectance_xyz: null, lux: 320.5 },
        },
      });
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(100); });
    const drawnTexts = activeCtx.fillText.mock.calls.map(([text]) => String(text));
    expect(drawnTexts).toContain("LIVE RAW");
    expect(drawnTexts).toContain("X 12.3");
    expect(drawnTexts).toContain("L 320.5");
    expect(drawBoxFrame).not.toHaveBeenCalled();

    activeCtx.fillText.mockClear();
    await act(async () => { await vi.advanceTimersByTimeAsync(1850); });
    const afterExpiry = activeCtx.fillText.mock.calls.map(([text]) => String(text));
    expect(afterExpiry).toContain("READY");
    expect(afterExpiry).not.toContain("LIVE RAW");
  });

  it("changes signature when status or readings change and paints cleanly via renderSimulatedOled", () => {
    const a = buildOledStatusSnapshot(baseFrame, null, false);
    const b = buildOledStatusSnapshot({ ...baseFrame, busy: true }, null, false);
    expect(getOledStatusSignature(a)).not.toBe(getOledStatusSignature(b));
    const canvas = document.createElement("canvas");
    renderSimulatedOled(canvas, b);
    expect(canvas.width).toBe(OLED_CANVAS_WIDTH);
    expect(activeCtx.fillText).toHaveBeenCalledWith("Measuring...", expect.any(Number), expect.any(Number));
  });
});
