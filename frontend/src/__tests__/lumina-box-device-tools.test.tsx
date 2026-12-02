import { Profiler } from "react";
import DeviceToolsDrawer from "../components/LuminaBoxDeviceTools";
import { drawBoxFrame } from "../api/luminaBoxPanel";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useLuminaBoxPanelController } from "../hooks/useLuminaBoxPanelController";
import { createLuminaBoxSerialStore } from "../stores/luminaBoxSerialStore";
import LuminaBoxDevicePanel from "../components/LuminaBoxDevicePanel";
import LuminaBoxVirtualFace from "../components/LuminaBoxVirtualFace";
import type { PanelCommand, PanelFrame } from "../api/luminaBoxPanel";
vi.mock("../api/luminaBoxPanel", async original => ({ ...await original<typeof import("../api/luminaBoxPanel")>(), drawBoxFrame: vi.fn() }));
afterEach(() => { cleanup(); vi.useRealTimers(); });
it("shares freshness, capture lock, ACK queue, boot changes and timeouts between drawer and scene", () => {
  vi.useFakeTimers();
  const store = createLuminaBoxSerialStore(() => null, { panelOnly: true });
  const frame: PanelFrame = { id: 1, rev: 1, boot: "d885ac5df138-01234567", loc: 1, busy: false, cal: 7, result: "view", pixels: "00".repeat(1024) };
  const send = vi.fn((_command: PanelCommand) => true);
  const setFrame = (patch: Partial<PanelFrame> = {}, age = 0) => store.setState({
    panelFrame: { ...frame, ...patch, receivedAt: Date.now() - age },
  });
  store.setState({ status: "connected", sendPanel: send });
  setFrame({}, 10000);
  function Harness({ locked }: { locked: boolean }) {
    const remote = useLuminaBoxPanelController(store, true, false, locked);
    return <><LuminaBoxDevicePanel store={store} remote={remote} /><LuminaBoxVirtualFace hideScreen enabled={remote.controlsReady} onPress={remote.press} /></>;
  }
  const view = render(<Harness locked={false} />);
  const buttons = () => Array.from(view.container.querySelectorAll<HTMLButtonElement>('button[data-panel-key="ok"]'));
  const sent = () => send.mock.calls.map(([c]) => c).filter(c=>c.type==="key");
  for (const b of buttons()) { expect(b).toBeDisabled(); fireEvent.click(b); }
  act(() => setFrame());
  view.rerender(<Harness locked />);
  for (const b of buttons()) { expect(b).toBeDisabled(); fireEvent.click(b); }
  expect(sent()).toHaveLength(0);
  view.rerender(<Harness locked={false} />);
  for (let i=0; i<4; i++) fireEvent.click(buttons()[i%2]);
  expect(sent()).toHaveLength(1);
  act(() => setFrame({ id:sent()[0].id, result:"pressed" }));
  expect(sent()).toHaveLength(2);
  act(() => setFrame({ id:sent()[1].id, boot:"d885ac5df138-cafebabe", result:"pressed" }));
  expect(sent()).toHaveLength(2);
  fireEvent.click(buttons()[0]);
  fireEvent.click(buttons()[1]);
  act(() => { vi.advanceTimersByTime(1200); });
  expect(sent()).toHaveLength(3);
  expect(screen.getByRole("status")).toHaveTextContent("按键响应超时，请确认屏幕状态");
});

it("paints raw frames at the drawer canvas without committing the drawer on each byte update", () => {
  const store = createLuminaBoxSerialStore(() => null, { panelOnly: true });
  const frame: PanelFrame = { id: 1, rev: 1, boot: "d885ac5df138-01234567", loc: 1, busy: false, cal: 7, result: "view", pixels: "00".repeat(1024) };
  store.setState({ status: "connected", panelFrame: { ...frame, receivedAt: Date.now() } });
  const onRender = vi.fn();
  const bridge = { state: "connected" as const, fresh: true, cal: 7, busy: false, autoEnabled: true,
    pause: vi.fn(), resume: vi.fn(), choose: vi.fn(), toggleAuto: vi.fn(), remote: {
      fresh: true, controlsReady: true, notice: "", press: vi.fn(), stateKey: "box_remote_live", cal: 7,
    } };
  const view = render(<Profiler id="drawer" onRender={onRender}><DeviceToolsDrawer tab="guided" store={store} guidedBridge={bridge} /></Profiler>);
  onRender.mockClear();
  vi.mocked(drawBoxFrame).mockClear();
  for (let id = 1; id <= 12; id++) {
    act(() => store.setState({ receivedBytes: id * 128,
      panelFrame: { ...frame, id, pixels: id.toString(16).padStart(2, "0").repeat(1024), receivedAt: Date.now() } }));
  }
  expect(drawBoxFrame).toHaveBeenCalledTimes(12);
  expect(onRender).not.toHaveBeenCalled();
  view.unmount();
  store.setState({ panelFrame: { ...frame, receivedAt: Date.now() } });
  expect(drawBoxFrame).toHaveBeenCalledTimes(12);
});
