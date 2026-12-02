import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import LuminaBoxLiveReadout from "../components/LuminaBoxLiveReadout";
import { useLuminaBoxGuidedSerialStore as store } from "../stores/luminaBoxGuidedSerialStore";
import type { PanelFrame } from "../api/luminaBoxPanel";
vi.mock("../i18n/context", () => ({ useI18n: () => ({ t: (key: string) => key, lang: "en" }) }));
afterEach(() => { cleanup(); store.setState({ panelFrame: null, lastMeasurement: null }); vi.useRealTimers(); });
it("expires a stationary sequence while the panel continues sending fresh frames", () => {
  vi.useFakeTimers();
  const frame: PanelFrame = { id: 1, rev: 1, boot: "d885ac5df138-01234567", loc: 1, busy: false, cal: 7, result: "view",
    pixels: "00".repeat(1024), live_supported: true, live: { at: 900, seq: 3, lights: "reflect", ready: true,
      xyz: [12,13,14], lux: 1, reflectance_xyz: [12,13,14] } };
  store.setState({ panelFrame: { ...frame, receivedAt: Date.now() } });
  render(<LuminaBoxLiveReadout calibrated supported serialConnected usbBusy={false} busy={false} onResumeLive={() => {}} />);
  expect(screen.getByText("12.00")).toBeInTheDocument();
  for (let i = 0; i < 15; i++) act(() => {
    vi.advanceTimersByTime(220);
    store.setState({ panelFrame: { ...frame, receivedAt: Date.now() } });
  });
  expect(screen.queryByText("12.00")).toBeNull();
  expect(screen.getAllByText("—")).toHaveLength(3);
  expect(screen.getByRole("status")).toHaveTextContent("box_live_status_waiting");
});

it("switches boot immediately, throttles within a boot, and expires the last sample", () => {
  vi.useFakeTimers();
  const push = (boot: string, seq: number, x: number) => store.setState({ panelFrame: {
    id: 1, rev: 1, loc: 1, busy: false, cal: 7, result: "view", pixels: "00".repeat(1024), boot,
    receivedAt: Date.now(), live_supported: true, live: { at: 500, seq, lights: "reflect", ready: true,
      xyz: [x, 22, 33], lux: 1, reflectance_xyz: [x, 22, 33] },
  } });
  push("boot-1", 1, 12);
  render(<LuminaBoxLiveReadout calibrated supported serialConnected usbBusy={false} busy={false} onResumeLive={() => {}} />);
  expect(screen.getByText("12.00")).toBeInTheDocument();
  act(() => { vi.advanceTimersByTime(10); push("boot-2", 1, 91); });
  expect(screen.queryByText("12.00")).toBeNull();
  expect(screen.getByText("91.00")).toBeInTheDocument();
  act(() => { vi.advanceTimersByTime(10); push("boot-2", 2, 92); });
  expect(screen.queryByText("92.00")).toBeNull();
  act(() => { vi.advanceTimersByTime(170); });
  expect(screen.getByText("92.00")).toBeInTheDocument();
  act(() => { vi.advanceTimersByTime(1810); });
  expect(screen.getAllByText("—")).toHaveLength(3);
});
