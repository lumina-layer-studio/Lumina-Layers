import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { drawBoxFrame, type PanelFrame } from "../api/luminaBoxPanel";
import { createLuminaBoxSerialStore } from "../stores/luminaBoxSerialStore";
import LuminaBoxGuideScene from "../components/LuminaBoxGuideScene";
import LuminaBoxVirtualFace from "../components/LuminaBoxVirtualFace";
import { applySimulatedButtonKey, createInitialLocalOledNavState, FIRMWARE_PAGE, resolveFirmwareOledSnapshot } from "../utils/luminaBoxOledNavigation";
import { buildFirmwareRenderedPage, getFirmwareOledSignature } from "../utils/luminaBoxOledPage";
import { OLED_CANVAS_HEIGHT, OLED_CANVAS_WIDTH, renderSimulatedOled } from "../utils/luminaBoxOledRenderer";

vi.unmock("@react-three/fiber");

vi.mock("../i18n/context", () => ({
  useI18n: () => ({ t: (key: string) => key, lang: "zh" }),
}));

vi.mock("../api/luminaBoxPanel", async (original) => ({
  ...await original<typeof import("../api/luminaBoxPanel")>(),
  drawBoxFrame: vi.fn(),
}));

function makeFakeContext() {
  return {
    fillStyle: "",
    strokeStyle: "",
    lineWidth: 1,
    font: "",
    textAlign: "left" as CanvasTextAlign,
    textBaseline: "alphabetic" as CanvasTextBaseline,
    fillRect: vi.fn(),
    strokeRect: vi.fn(),
    fillText: vi.fn(),
    measureText: vi.fn((text: string) => ({ width: text.length * 40 })),
    beginPath: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    quadraticCurveTo: vi.fn(),
    closePath: vi.fn(),
    arc: vi.fn(),
    fill: vi.fn(),
    stroke: vi.fn(),
  };
}

let fakeCtx = makeFakeContext();

beforeEach(() => {
  fakeCtx = makeFakeContext();
  const canvas: { getContext(id: "2d"): CanvasRenderingContext2D | null } = HTMLCanvasElement.prototype;
  vi.spyOn(canvas, "getContext").mockReturnValue(fakeCtx as unknown as CanvasRenderingContext2D);
  vi.useFakeTimers();
  vi.clearAllMocks();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("1:1 WouoUI firmware HD simulated OLED", () => {
  it("maps original firmware pages (Main, Thickness, Manual, Result, Calibration, MsgWin) faithfully from loc/cal/live", () => {
    // 0x0100 Main menu uncalibrated vs calibrated
    const mainEmpty = buildFirmwareRenderedPage({ loc: 0x0100, cal: 0, busy: false });
    expect(mainEmpty.kind).toBe("list");
    expect(mainEmpty.scrollable).toBe(true);
    expect(mainEmpty.rows?.map((r) => r.text)).toEqual([
      "> Auto", "> Reflect", "> Transmit", "> Manual", "> White Cal", "> Black Cal", "> Trans Cal",
    ]);
    expect(mainEmpty.rows?.[0].rightText).toBe("NeedCal");
    expect(mainEmpty.rows?.[4].rightText).toBe("Empty");

    const mainReady = buildFirmwareRenderedPage({ loc: 0x0103, cal: 7, busy: false, thicknessIndex: 2 });
    expect(mainReady.selectItem).toBe(3);
    expect(mainReady.rows?.[0].rightText).toBe("Ready");
    expect(mainReady.rows?.[2].rightText).toBe("d=0.24");
    expect(mainReady.rows?.[4].rightText).toBe("DONE");
    expect(mainReady.rows?.[5].rightText).toBe("DONE");
    expect(mainReady.rows?.[6].rightText).toBe("DONE");

    // 0x0202 Thickness radio list
    const thick = buildFirmwareRenderedPage({ loc: 0x0202, cal: 7, busy: false, thicknessIndex: 2 });
    expect(thick.rows).toHaveLength(7);
    expect(thick.rows?.[2]).toEqual({ text: "# 0.24 mm", checkbox: { checked: true } });

    // 0x0c01 Manual live readout
    const manual = buildFirmwareRenderedPage({
      loc: 0x0c01,
      cal: 7,
      busy: false,
      live: {
        seq: 5,
        at: 1000,
        ready: true,
        lights: "reflect",
        xyz: [26.44, 44.82, 76.19],
        lux: 245.6,
        reflectance_xyz: [26.44, 44.82, 76.19],
      },
    });
    expect(manual.kind).toBe("manual");
    expect(manual.manual).toEqual({
      selected: 1,
      l1On: false,
      l2On: true,
      x: "26.4",
      y: "44.8",
      z: "76.2",
      lux: "245.6",
    });

    // 0x0d00 Busy MsgWin
    const busyWin = buildFirmwareRenderedPage({ loc: 0x0d00, cal: 7, busy: true });
    expect(busyWin.kind).toBe("message");
    expect(busyWin.messageLines).toEqual(["Detecting...", "Please wait"]);
    expect(getFirmwareOledSignature(busyWin)).not.toBe(getFirmwareOledSignature(manual));
  });

  it("distinguishes absent manual and result channels from measured zero", () => {
    const manual = buildFirmwareRenderedPage({ loc: 0xc00, cal: 7, busy: false });
    expect(manual.manual).toMatchObject({ x: "—", lux: "—" });
    const reflect = { loc: 0x0400, cal: 7, busy: false };
    expect(buildFirmwareRenderedPage(reflect).rows?.[2].rightText).toBe("—");
    expect(buildFirmwareRenderedPage({ ...reflect, lastMeasurement: { protocol: "lumina-box", version: 2,
      type: "measurement", mode: "reflect", measurement_id: "zero", thickness_mm: 0.08, reflectance_xyz: [0,0,0] } }).rows?.[2].rightText).toMatch(/000000/);
  });

  it("applies 0 ms local WouoUI button state transitions and reconciles cleanly when hardware rev advances", () => {
    let nav = createInitialLocalOledNavState();
    // Main Menu: down x3 -> Manual (0x0103), OK -> Manual page (0x0c00), down -> L2 (0x0c01), OK -> L2 ON
    nav = applySimulatedButtonKey(nav, "down", 7, 100, 1);
    expect(nav.loc).toBe(0x0101);
    nav = applySimulatedButtonKey(nav, "down", 7, 110, 1);
    nav = applySimulatedButtonKey(nav, "down", 7, 120, 1);
    expect(nav.loc).toBe(0x0103);
    nav = applySimulatedButtonKey(nav, "ok", 7, 130, 1);
    expect(nav.loc).toBe(0x0c00);
    nav = applySimulatedButtonKey(nav, "down", 7, 140, 1);
    expect(nav.loc).toBe(0x0c01);
    nav = applySimulatedButtonKey(nav, "ok", 7, 150, 1);
    expect(nav.l2On).toBe(true);

    // Before firmware rev advances, optimistic state leads immediately
    const optimisticSnap = resolveFirmwareOledSnapshot(
      { loc: 0x0100, cal: 7, busy: false, rev: 1, live: undefined },
      null,
      nav,
      200,
    );
    expect(optimisticSnap.loc).toBe(0x0c01);
    expect(optimisticSnap.lightOverride?.l2).toBe(true);

    // Once firmware rev advances, hardware loc/live takes over authoritatively
    const syncedSnap = resolveFirmwareOledSnapshot(
      { loc: 0x0104, cal: 7, busy: false, rev: 2, live: undefined },
      null,
      nav,
      210,
    );
    expect(syncedSnap.loc).toBe(0x0104);
  });

  it("renders 8x HiDPI (1024x512) WouoUI directly from structured loc/live fields without drawBoxFrame or bitmap polling", () => {
    const store = createLuminaBoxSerialStore(() => null, { panelOnly: true });
    const sendPanel = vi.fn(() => true);
    const frame: PanelFrame = {
      id: 1,
      boot: "d885ac5df138-12345678",
      rev: 2,
      loc: (FIRMWARE_PAGE.MANUAL << 8) | 1,
      busy: false,
      cal: 7,
      result: "view",
      pixels: "ff".repeat(1024),
      live_supported: true,
      live: {
        seq: 1,
        at: 100,
        ready: true,
        lights: "reflect",
        xyz: [26.4, 44.8, 76.2],
        lux: 245.0,
        reflectance_xyz: [26.4, 44.8, 76.2],
      },
    };
    store.setState({
      status: "connected",
      sendPanel,
      panelFrame: { ...frame, receivedAt: Date.now() },
    });

    const onPress = vi.fn(() => true);
    render(<LuminaBoxVirtualFace store={store} enabled onPress={onPress} />);

    const canvas = document.querySelector("canvas[data-screen-mode='simulated']") as HTMLCanvasElement;
    expect(canvas).not.toBeNull();
    expect(canvas.width).toBe(OLED_CANVAS_WIDTH);
    expect(canvas.height).toBe(OLED_CANVAS_HEIGHT);

    // Must NEVER draw raw serial pixels or initiate serial bitmap polls.
    expect(drawBoxFrame).not.toHaveBeenCalled();
    expect(sendPanel).not.toHaveBeenCalled();

    const texts = () => fakeCtx.fillText.mock.calls.map(([text]) => String(text));
    expect(texts()).toContain("Manual");
    expect(texts()).toContain("L1 OFF");
    expect(texts()).toContain("L2 ON");
    expect(texts()).toContain("26.4");
    expect(texts()).toContain("44.8");
    expect(texts()).toContain("76.2");
    expect(texts()).toContain("245.0");
    expect(texts()).toContain("OK:Switch Back:Exit");

    // Push updated live numeric values (ignoring pixels completely)
    fakeCtx.fillText.mockClear();
    act(() => {
      store.setState({
        panelFrame: {
          ...frame,
          id: 2,
          pixels: "aa".repeat(1024),
          receivedAt: Date.now(),
          live: {
            seq: 2,
            at: 200,
            ready: true,
            lights: "reflect",
            xyz: [31.2, 52.5, 81.8],
            lux: 312.4,
            reflectance_xyz: [31.2, 52.5, 81.8],
          },
        },
      });
      vi.advanceTimersByTime(100);
    });
    expect(drawBoxFrame).not.toHaveBeenCalled();
    expect(texts()).toContain("31.2");
    expect(texts()).toContain("52.5");
    expect(texts()).toContain("81.8");
    expect(texts()).toContain("312.4");

    // Pressing Back immediately navigates back to Main Menu at 0 ms without waiting for serial frame
    fakeCtx.fillText.mockClear();
    fireEvent.click(screen.getByRole("button", { name: "box_remote_back" }));
    expect(onPress).toHaveBeenCalledWith("back");
    expect(texts()).toContain("> Auto");
    expect(texts()).toContain("> Manual");
  });

  it("renders four functional DOM keys outside the canvas after WebGL creation is denied", async () => {
    const canvas: { getContext(kind: string): unknown } = HTMLCanvasElement.prototype;
    vi.mocked(canvas.getContext).mockImplementation(kind => kind === "2d" ? fakeCtx : null);
    const error = vi.spyOn(console, "error");
    const press = vi.fn((_key: string) => true);
    const view = render(<LuminaBoxGuideScene enabled onPress={press} phase="idle" previousPatch={0} sampleCount={0} showCard={false} />);
    await act(async () => { await Promise.resolve(); });
    const face = screen.getByTestId("box-virtual-face");
    expect(face.closest("canvas")).toBeNull();
    expect(face.querySelector("canvas")).not.toBeNull();
    const keys = Array.from(face.querySelectorAll("button"));
    expect(keys).toHaveLength(4);
    for (const key of keys) fireEvent.click(key);
    expect(press.mock.calls.map(([key]) => key)).toEqual(["up", "ok", "down", "back"]);
    expect(error).not.toHaveBeenCalled();
    view.unmount();
  });

  it("suspends OLED painting when hidden and expires a repeated sample before showing it again", () => {
    const store = createLuminaBoxSerialStore(() => null, { panelOnly: true });
    const frame: PanelFrame = { id: 1, boot: "d885ac5df138-12345678", rev: 1, loc: FIRMWARE_PAGE.MANUAL << 8,
      busy: false, cal: 7, result: "view", pixels: "00".repeat(1024), live_supported: true,
      live: { seq: 1, at: 4, ready: true, lights: "reflect", xyz: [20,30,40], reflectance_xyz: [20,30,40], lux: 5 } };
    const receivedAt = Date.now();
    store.setState({ status: "connected", panelFrame: { ...frame, receivedAt, liveReceivedAt: receivedAt } });
    const props = { store, enabled: false, onPress: () => false };
    const view = render(<LuminaBoxVirtualFace {...props} />);
    expect(fakeCtx.fillText.mock.calls.map(([label]) => label)).toContain("20.0");
    view.rerender(<LuminaBoxVirtualFace {...props} visible={false} />);
    fakeCtx.fillText.mockClear();
    act(() => { vi.advanceTimersByTime(2200); store.setState({ panelFrame: { ...frame, receivedAt: Date.now(), liveReceivedAt: receivedAt } }); });
    expect(fakeCtx.fillText).not.toHaveBeenCalled();
    view.rerender(<LuminaBoxVirtualFace {...props} />);
    const text = fakeCtx.fillText.mock.calls.map(([label]) => label);
    expect(text).not.toContain("20.0");
    expect(text).toContain("—");
    view.unmount();
    fakeCtx.fillText.mockClear();
    act(() => { vi.advanceTimersByTime(2200); store.setState({ panelFrame: null }); });
    expect(fakeCtx.fillText).not.toHaveBeenCalled();
  });

  it("keeps the screen on the hardware page after a rejected key", () => {
    const store = createLuminaBoxSerialStore(() => null, { panelOnly: true });
    render(<LuminaBoxVirtualFace store={store} enabled onPress={() => false} />);
    fakeCtx.fillText.mockClear();
    fireEvent.click(screen.getByRole("button", { name: "box_remote_down" }));
    expect(fakeCtx.fillText).not.toHaveBeenCalled();
  });

  it("renders standalone 1024x512 WouoUI main menu cleanly", () => {
    const canvas = document.createElement("canvas");
    const page = buildFirmwareRenderedPage({ loc: 0x0101, cal: 7, busy: false });
    renderSimulatedOled(canvas, page);
    expect(page.selectItem).toBe(1);
    expect(canvas.width).toBe(1024);
    expect(canvas.height).toBe(512);
  });
});
