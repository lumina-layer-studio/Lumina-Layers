import { Profiler } from "react";
import { act, cleanup, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LuminaBoxVirtualFace from "../components/LuminaBoxVirtualFace";
import { useLuminaBoxPanelController } from "../hooks/useLuminaBoxPanelController";
import { createLuminaBoxSerialStore } from "../stores/luminaBoxSerialStore";
import { type PanelFrame } from "../api/luminaBoxPanel";

vi.mock("../i18n/context", () => ({ useI18n: () => ({ t: (key: string) => key, lang: "zh" }) }));
vi.mock("../api/luminaBoxPanel", async (original) => ({
  ...await original<typeof import("../api/luminaBoxPanel")>(), drawBoxFrame: vi.fn(),
}));
const frame: PanelFrame = { id: 1, boot: "d885ac5df138-12345678", rev: 4, loc: 0x101,
  cal: 7, busy: false, result: "view", pixels: "a5".repeat(1024) };

beforeEach(() => { vi.useFakeTimers(); vi.clearAllMocks(); localStorage.clear(); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); });

describe("unified virtual BOX controls", () => {
  it("routes all four device buttons", () => {
    const press = vi.fn();
    const view = render(<LuminaBoxVirtualFace hideScreen enabled onPress={press} />);
    for (const key of ["up", "down", "ok", "back"]) fireEvent.click(screen.getByRole("button", { name: "box_remote_" + key }));
    expect(press.mock.calls.map(([key]) => key)).toEqual(["up", "down", "ok", "back"]);
    view.rerender(<LuminaBoxVirtualFace hideScreen enabled={false} onPress={press} />);
    expect(screen.getAllByRole("button").every((button) => (button as HTMLButtonElement).disabled)).toBe(true);
  });

  it("stops manual polling and key presses while automatic acquisition owns the same connection", async () => {
    const store = createLuminaBoxSerialStore(() => null, { panelOnly: true });
    const send = vi.fn((command) => {
      queueMicrotask(() => store.setState({ panelFrame: { ...frame, id: command.id,
        result: command.type === "key" ? "pressed" : "view", receivedAt: Date.now() } }));
      return true;
    });
    store.setState({ status: "connected", sendPanel: send });
    const hook = renderHook(({ locked }) => useLuminaBoxPanelController(store, true, locked), { initialProps: { locked: false } });
    await act(async () => { await vi.advanceTimersByTimeAsync(20); });
    expect(hook.result.current.controlsReady).toBe(true);
    act(() => { hook.result.current.press("down"); });
    expect(send.mock.calls.find(([command]) => command.type === "key")?.[0]).toMatchObject({ key: "down", boot: frame.boot, rev: frame.rev });
    await act(async () => { await vi.advanceTimersByTimeAsync(20); });
    hook.rerender({ locked: true });
    const count = send.mock.calls.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
    expect(send).toHaveBeenCalledTimes(count);
    expect(hook.result.current.controlsReady).toBe(false);
    expect(hook.result.current.press("ok")).toBe(false);
    hook.rerender({ locked: false });
    await act(async () => { await vi.advanceTimersByTimeAsync(20); });
    expect(hook.result.current.controlsReady).toBe(true);
    expect(send.mock.calls.length).toBeGreaterThan(count);
  });

  it("keeps all four buttons enabled with 0 React re-renders during rapid sequential clicks and delivers every key in order", async () => {
    const store = createLuminaBoxSerialStore(() => null, { panelOnly: true });
    let currentRev = 4;
    const sentKeys: Array<{ key: string; rev: number }> = [];
    const send = vi.fn((command) => {
      if (command.type === "key") {
        sentKeys.push({ key: command.key, rev: command.rev });
        setTimeout(() => {
          currentRev += 1;
          store.setState({
            panelFrame: { ...frame, id: command.id, rev: currentRev, result: "pressed", receivedAt: Date.now() },
          });
        }, 80);
      } else {
        setTimeout(() => {
          store.setState({
            panelFrame: { ...frame, id: command.id, rev: currentRev, result: "view", receivedAt: Date.now() },
          });
        }, 20);
      }
      return true;
    });
    store.setState({ status: "connected", sendPanel: send });

    const faceRenders = vi.fn();
    function Harness() {
      const remote = useLuminaBoxPanelController(store, true, false);
      return (
        <Profiler id="virtual-face" onRender={faceRenders}>
          <LuminaBoxVirtualFace hideScreen enabled={remote.controlsReady} onPress={remote.press} />
        </Profiler>
      );
    }

    render(<Harness />);
    // Wait for initial view frame so controls become ready.
    await act(async () => { await vi.advanceTimersByTimeAsync(30); });
    const buttons = () => screen.getAllByRole("button") as HTMLButtonElement[];
    expect(buttons().every((b) => !b.disabled)).toBe(true);

    // Freeze baseline render count once live & ready.
    const baselineRenders = faceRenders.mock.calls.length;

    // Rapidly click ↓, ↓, ✓ while the first key is still in flight (~80ms hardware RTT).
    fireEvent.click(screen.getByRole("button", { name: "box_remote_down" }));
    expect(buttons().every((b) => !b.disabled)).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "box_remote_down" }));
    expect(buttons().every((b) => !b.disabled)).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "box_remote_ok" }));
    expect(buttons().every((b) => !b.disabled)).toBe(true);

    // Let first 3 keys round-trip sequentially (3 × 80ms = 240ms) and verify disabled never flips.
    await act(async () => { await vi.advanceTimersByTimeAsync(90); });
    expect(buttons().every((b) => !b.disabled)).toBe(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(90); });
    expect(buttons().every((b) => !b.disabled)).toBe(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(90); });
    expect(buttons().every((b) => !b.disabled)).toBe(true);

    // 4th click (↶ back) immediately after previous ack (zero artificial 200ms settle lockout!).
    fireEvent.click(screen.getByRole("button", { name: "box_remote_back" }));
    expect(buttons().every((b) => !b.disabled)).toBe(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(90); });
    expect(buttons().every((b) => !b.disabled)).toBe(true);

    // Hard assertions: 0 VirtualFace React re-renders across all 4 clicks, all 4 keys delivered in order with fresh rev!
    expect(faceRenders.mock.calls.length - baselineRenders).toBe(0);
    expect(sentKeys).toEqual([
      { key: "down", rev: 4 },
      { key: "down", rev: 5 },
      { key: "ok", rev: 6 },
      { key: "back", rev: 7 },
    ]);
  });

  it("disables buttons and drops queued keys when firmware reports busy or disconnects", async () => {
    const store = createLuminaBoxSerialStore(() => null, { panelOnly: true });
    let nextBusy = false;
    const sentKeys: string[] = [];
    const send = vi.fn((command) => {
      if (command.type === "key") {
        sentKeys.push(command.key);
        setTimeout(() => {
          store.setState({
            panelFrame: {
              ...frame,
              id: command.id,
              rev: frame.rev + sentKeys.length,
              busy: nextBusy,
              result: nextBusy ? "busy" : "pressed",
              receivedAt: Date.now(),
            },
          });
        }, 60);
      } else {
        setTimeout(() => {
          store.setState({
            panelFrame: { ...frame, id: command.id, busy: nextBusy, result: "view", receivedAt: Date.now() },
          });
        }, 20);
      }
      return true;
    });
    store.setState({ status: "connected", sendPanel: send });

    function Harness() {
      const remote = useLuminaBoxPanelController(store, true, false);
      return <LuminaBoxVirtualFace hideScreen enabled={remote.controlsReady} onPress={remote.press} />;
    }

    render(<Harness />);
    await act(async () => { await vi.advanceTimersByTimeAsync(30); });
    const buttons = () => screen.getAllByRole("button") as HTMLButtonElement[];
    expect(buttons().every((b) => !b.disabled)).toBe(true);

    // Start a measurement (firmware answers busy: true) while a second key is queued -> queue must be cleared.
    nextBusy = true;
    fireEvent.click(screen.getByRole("button", { name: "box_remote_ok" }));
    fireEvent.click(screen.getByRole("button", { name: "box_remote_down" }));
    await act(async () => { await vi.advanceTimersByTimeAsync(100); });
    expect(sentKeys).toEqual(["ok"]);
    expect(buttons().every((b) => b.disabled)).toBe(true);

    // Firmware finishes measurement (busy: false) -> buttons re-enable cleanly.
    nextBusy = false;
    await act(async () => { await vi.advanceTimersByTimeAsync(250); });
    expect(buttons().every((b) => !b.disabled)).toBe(true);

    // Hardware disconnects -> buttons disable immediately.
    act(() => { store.setState({ status: "disconnected", panelFrame: null }); });
    expect(buttons().every((b) => b.disabled)).toBe(true);
  });
});
