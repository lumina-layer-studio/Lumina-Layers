import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { PanelFrame } from "../api/luminaBoxPanel";
import { useLuminaBoxGuidedSerialStore } from "../stores/luminaBoxGuidedSerialStore";
import { listBackedGradientDatasets } from "../api/luminaBoxBackedGradient";
import { listLuminaBoxBackingMaterials } from "../api/luminaBoxMaterials";
import { BoxGuideReader } from "../api/luminaBoxGuided";
import { I18nProvider } from "../i18n/context";
import LuminaBoxGuidedCapture from "../components/LuminaBoxGuidedCapture";

const sceneRenderCounter = vi.hoisted(() => ({ count: 0 }));

vi.mock("../components/LuminaBoxGuideScene", async () => {
  const React = await import("react");
  const MockScene = React.memo(function MockScene() {
    sceneRenderCounter.count += 1;
    return <div data-testid="mock-3d-guide-scene" />;
  });
  return { default: MockScene };
});

vi.mock("../api/luminaBoxBackedGradient", async (original) => ({
  ...await original<typeof import("../api/luminaBoxBackedGradient")>(),
  listBackedGradientDatasets: vi.fn(),
}));

vi.mock("../api/luminaBoxMaterials", async (original) => ({
  ...await original<typeof import("../api/luminaBoxMaterials")>(),
  listLuminaBoxBackingMaterials: vi.fn(),
}));

vi.mock("../hooks/useLuminaBoxDeviceConnection", () => ({
  useLuminaBoxDeviceConnection: () => ({
    state: "connected",
    enabled: true,
    choose: vi.fn(),
    pause: vi.fn(),
    resume: vi.fn(),
  }),
}));

const BOOT = "d885ac5df138-12345678";
const BASE_FRAME: PanelFrame = {
  id: 1,
  boot: BOOT,
  rev: 1,
  loc: 0x0c01,
  busy: false,
  cal: 7,
  result: "view",
  pixels: "00".repeat(1024),
  live_supported: true,
};

const initialStoreState = useLuminaBoxGuidedSerialStore.getState();

beforeEach(() => {
  vi.useFakeTimers();
  vi.clearAllMocks();
  localStorage.clear();
  sceneRenderCounter.count = 0;

  vi.mocked(listBackedGradientDatasets).mockResolvedValue([]);
  vi.mocked(listLuminaBoxBackingMaterials).mockResolvedValue([
    { material_id: "w1", role: "W", name: "White PLA", status: "ready" },
    { material_id: "k1", role: "K", name: "Black PLA", status: "ready" },
  ]);
  vi.spyOn(BoxGuideReader.prototype, "startLive").mockResolvedValue(true);

  useLuminaBoxGuidedSerialStore.setState({
    status: "connected",
    mode: "panel",
    issue: null,
    receivedBytes: 0,
    receivedCount: 0,
    lastMeasurement: null,
    sendPanel: vi.fn(() => true),
    disconnect: vi.fn(async () => undefined),
    panelFrame: {
      ...BASE_FRAME,
      receivedAt: Date.now(),
      live: {
        seq: 1,
        at: 1000,
        ready: true,
        lights: "reflect",
        xyz: [10, 20, 30],
        lux: 50,
        reflectance_xyz: [10.0, 20.0, 30.0],
      },
    },
  });
});

afterEach(() => {
  cleanup();
  useLuminaBoxGuidedSerialStore.setState(initialStoreState);
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("high-frequency live XYZ render isolation", () => {
  it("causes zero extra re-renders on the 3D scene when 50 consecutive live XYZ frames arrive", async () => {
    render(
      <I18nProvider>
        <LuminaBoxGuidedCapture />
      </I18nProvider>,
    );

    // Hydration renders the stage and starts the initial USB setup.
    await act(async () => {});
    await act(async () => {
      await vi.advanceTimersByTimeAsync(350);
    });

    expect(BoxGuideReader.prototype.startLive).toHaveBeenCalledOnce();
    expect(screen.getByTestId("mock-3d-guide-scene")).toBeInTheDocument();
    const rendersBeforeFlood = sceneRenderCounter.count;

    // Push 50 rapid live XYZ telemetry frames + serial byte counter increments.
    for (let i = 1; i <= 50; i += 1) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(25);
        useLuminaBoxGuidedSerialStore.setState((prev) => ({
          receivedBytes: prev.receivedBytes + 128,
          panelFrame: {
            ...BASE_FRAME,
            id: i + 1,
            receivedAt: Date.now(),
            live: {
              seq: i + 1,
              at: 1000 + i * 25,
              ready: true,
              lights: "reflect",
              xyz: [40 + i * 0.1, 50 + i * 0.1, 60 + i * 0.1],
              lux: 80,
              reflectance_xyz: [40 + i * 0.1, 50 + i * 0.1, 60 + i * 0.1],
            },
          },
        }));
      });
    }

    // Flush the trailing 180ms throttle timer on the isolated leaf readout.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(250);
    });

    // The 3D scene MUST NOT re-render during the entire 50-frame telemetry flood!
    expect(sceneRenderCounter.count - rendersBeforeFlood).toBe(0);

    // Meanwhile, the isolated live readout leaf accurately shows the final reading (45.00 / 55.00 / 65.00).
    const readout = screen.getByTestId("lumina-box-live-readout");
    expect(readout).toHaveTextContent("45.00");
    expect(readout).toHaveTextContent("55.00");
    expect(readout).toHaveTextContent("65.00");
  });
});
