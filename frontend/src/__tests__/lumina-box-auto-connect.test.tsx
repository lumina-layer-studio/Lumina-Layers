import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { getLuminaBoxSerialApi, type LuminaBoxSerialPort } from "../api/luminaBoxSerial";
import { useLuminaBoxPanelController } from "../hooks/useLuminaBoxPanelController";
import { useLuminaBoxDeviceConnection } from "../hooks/useLuminaBoxDeviceConnection";
import { useLuminaBoxGuidedSerialStore as store } from "../stores/luminaBoxGuidedSerialStore";

vi.mock("../api/luminaBoxSerial", async (original) => ({
  ...await original<typeof import("../api/luminaBoxSerial")>(), getLuminaBoxSerialApi: vi.fn(),
}));
const initial = store.getState();
const port = (): LuminaBoxSerialPort => ({ readable: null, open: vi.fn(async () => {}), close: vi.fn(async () => {}) });
const advance = async (ms: number) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };

beforeEach(() => {
  vi.useFakeTimers(); vi.clearAllMocks();
  store.setState({ status: "disconnected", panelFrame: null, issue: null,
    connectPanel: vi.fn(() => store.setState({ status: "connected" })),
    disconnect: vi.fn(async () => { store.setState({ status: "disconnected", panelFrame: null }); }) });
});
afterEach(() => { cleanup(); store.setState(initial); vi.useRealTimers(); });

describe("BOX plug and play", () => {
  it.each([6100, 35000])("stops panel polling for %i ms hidden and probes on resume without closing the port", async (duration) => {
    const sendPanel = vi.fn(() => true);
    const frame = { id: 1, boot: "d885ac5df138-12345678", rev: 1, loc: 0, busy: false, cal: 7,
      result: "view" as const, pixels: "00".repeat(1024), receivedAt: Date.now() };
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    try {
      store.setState({ status: "connected", panelFrame: frame, sendPanel });
      renderHook(() => { useLuminaBoxPanelController(store); return useLuminaBoxDeviceConnection(false); });
      await advance(1);
      hidden.mockReturnValue(true);
      document.dispatchEvent(new Event("visibilitychange"));
      sendPanel.mockClear();
      await advance(duration);
      expect(sendPanel).not.toHaveBeenCalled();
      expect(store.getState().disconnect).not.toHaveBeenCalled();
      hidden.mockReturnValue(false);
      act(() => document.dispatchEvent(new Event("visibilitychange")));
      await advance(1);
      expect(sendPanel).toHaveBeenCalledWith({ type: "view", id: expect.any(Number) });
      expect(store.getState().disconnect).not.toHaveBeenCalled();
      await advance(6100);
      expect(store.getState().disconnect).not.toHaveBeenCalled();
    } finally { hidden.mockRestore(); }
  });

  it("releases a disconnected transport in the background and enumerates once on return", async () => {
    const next = port();
    const getPorts = vi.fn(async () => [next]);
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    vi.mocked(getLuminaBoxSerialApi).mockReturnValue({ discovery: "native", getPorts, requestPort: vi.fn() });
    try {
      store.setState({ status: "connected", panelFrame: { id: 1, rev: 1, boot: "d885ac5df138-12345678", loc: 0,
        busy: false, cal: 7, result: "view", pixels: "00".repeat(1024), receivedAt: Date.now() } });
      renderHook(() => useLuminaBoxDeviceConnection(false));
      await advance(1);
      hidden.mockReturnValue(true);
      act(() => document.dispatchEvent(new Event("visibilitychange")));
      act(() => store.setState({ status: "disconnected", issue: "connection_lost", panelFrame: null }));
      await advance(35000);
      expect(getPorts).not.toHaveBeenCalled();
      hidden.mockReturnValue(false);
      act(() => document.dispatchEvent(new Event("visibilitychange")));
      await advance(1501);
      expect(getPorts).toHaveBeenCalledOnce();
      expect(store.getState().connectPanel).toHaveBeenCalledWith(next);
      expect(store.getState().connectPanel).toHaveBeenCalledTimes(1);
    } finally { hidden.mockRestore(); }
  });

  it("drops a delayed manual port change after leaving", async () => {
    let finish!: () => void;
    store.setState({ status: "connected", disconnect: () => new Promise<void>((resolve) => { finish = resolve; }) });
    const hook = renderHook(() => useLuminaBoxDeviceConnection(false));
    act(() => hook.result.current.choose());
    hook.unmount();
    store.setState({ status: "disconnected" });
    await act(async () => finish());
    expect(store.getState().connectPanel).not.toHaveBeenCalled();
  });

  it("waits for insertion, verifies a real panel frame, and reconnects after unplugging without a chooser", async () => {
    let ports: LuminaBoxSerialPort[] = [];
    const choose = vi.fn();
    vi.mocked(getLuminaBoxSerialApi).mockReturnValue({ discovery: "native", requestPort: choose, getPorts: async () => ports });
    const hook = renderHook(() => useLuminaBoxDeviceConnection(false));
    await advance(1);
    expect(hook.result.current.state).toBe("waiting");
    const first = port(); ports = [first];
    await advance(1500);
    expect(store.getState().connectPanel).toHaveBeenCalledWith(first);
    expect(hook.result.current.state).toBe("connecting");
    act(() => store.setState({ panelFrame: { id: 1, boot: "d885ac5df138-12345678", rev: 1, loc: 0x101,
      busy: false, cal: 7, result: "view", pixels: "00".repeat(1024), receivedAt: Date.now() } }));
    await advance(1500);
    expect(hook.result.current.state).toBe("connected");
    ports = [];
    act(() => store.setState({ status: "disconnected", panelFrame: null }));
    await advance(1500);
    expect(hook.result.current.state).toBe("reconnecting");
    const second = port(); ports = [second];
    await advance(1500);
    expect(store.getState().connectPanel).toHaveBeenLastCalledWith(second);
    expect(choose).not.toHaveBeenCalled();
  });

  it("reopens an authorized browser device after a physical disconnect and resumes its live frames", async () => {
    const device = () => {
      let input!: ReadableStreamDefaultController<Uint8Array>;
      return Object.assign(new EventTarget(), {
        ...port(),
        getInfo: () => ({ usbVendorId: 0x303a, usbProductId: 0x1001 }),
        readable: new ReadableStream<Uint8Array>({ start: controller => { input = controller; } }),
        writable: new WritableStream<Uint8Array>({ write: (chunk) => {
          const command = JSON.parse(new TextDecoder().decode(chunk)) as { id: number };
          input.enqueue(new TextEncoder().encode(JSON.stringify({ protocol: "lumina-box-panel", version: 1,
            type: "frame", id: command.id, boot: "d885ac5df138-12345678", rev: 1, loc: 0x0c01,
            busy: false, cal: 7, result: "view", pixels: "00".repeat(1024), live_supported: true,
            live: { seq: 1, at: 500, ready: true, lights: "reflect", xyz: [1, 2, 3],
              lux: 1, reflectance_xyz: [1, 2, 3] } }) + "\n"));
        } }),
      });
    };
    const first = device(), replacement = device();
    let authorized = [first];
    const requestPort = vi.fn();
    vi.mocked(getLuminaBoxSerialApi).mockReturnValue({ requestPort, getPorts: async () => authorized });
    store.setState({ connectPanel: initial.connectPanel, disconnect: initial.disconnect, sendPanel: initial.sendPanel });
    try {
      const hook = renderHook(() => {
        useLuminaBoxPanelController(store);
        return useLuminaBoxDeviceConnection(false);
      });
      await advance(2000);
      expect(hook.result.current.state).toBe("connected");
      expect(store.getState().panelFrame?.live?.seq).toBe(1);
      authorized = [];
      act(() => first.dispatchEvent(new Event("disconnect")));
      await advance(1500);
      expect(first.close).toHaveBeenCalledOnce();
      expect(hook.result.current.state).toBe("reconnecting");
      authorized = [replacement];
      await advance(3200);
      expect(hook.result.current.state).toBe("connected");
      expect(store.getState().panelFrame?.live?.seq).toBe(1);
      expect(replacement.open).toHaveBeenCalledOnce();
      expect(requestPort).not.toHaveBeenCalled();
    } finally { await act(async () => { await initial.disconnect(); }); }
  });

  it("never picks arbitrarily among multiple devices or silently asks for browser permission", async () => {
    const choose = vi.fn();
    vi.mocked(getLuminaBoxSerialApi).mockReturnValue({ requestPort: choose, getPorts: async () => [port(), port()] });
    const hook = renderHook(() => useLuminaBoxDeviceConnection(false));
    await advance(1);
    expect(hook.result.current.state).toBe("multiple");
    expect(store.getState().connectPanel).not.toHaveBeenCalled();
    hook.unmount();
    vi.mocked(getLuminaBoxSerialApi).mockReturnValue({ requestPort: choose, getPorts: async () => [] });
    const browser = renderHook(() => useLuminaBoxDeviceConnection(false));
    await advance(1);
    expect(browser.result.current.state).toBe("authorize");
    expect(choose).not.toHaveBeenCalled();
    act(() => browser.result.current.choose());
    expect(store.getState().connectPanel).toHaveBeenCalledWith();
  });

  it("ignores an unrelated authorized serial device and cancels delayed discovery on unmount", async () => {
    let resolve!: (ports: LuminaBoxSerialPort[]) => void;
    vi.mocked(getLuminaBoxSerialApi).mockReturnValue({ requestPort: vi.fn(), getPorts: () => new Promise((done) => { resolve = done; }) });
    const hook = renderHook(() => useLuminaBoxDeviceConnection(false));
    await advance(1);
    hook.unmount();
    await act(async () => resolve([port()]));
    expect(store.getState().connectPanel).not.toHaveBeenCalled();
    vi.mocked(getLuminaBoxSerialApi).mockReturnValue({ requestPort: vi.fn(), getPorts: async () => [{ ...port(), getInfo: () => ({ usbVendorId: 0x1a86, usbProductId: 0x7523 }) }] });
    renderHook(() => useLuminaBoxDeviceConnection(false));
    await advance(1);
    expect(store.getState().connectPanel).not.toHaveBeenCalled();
  });

  it("does not interrupt a full acquisition cycle and respects an explicit pause of automatic connection", async () => {
    vi.mocked(getLuminaBoxSerialApi).mockReturnValue({ discovery: "native", requestPort: vi.fn(), getPorts: async () => [port()] });
    const hook = renderHook(({ busy }) => useLuminaBoxDeviceConnection(busy), { initialProps: { busy: true } });
    await advance(15000);
    expect(store.getState().connectPanel).not.toHaveBeenCalled();
    hook.rerender({ busy: false });
    await advance(1500);
    expect(store.getState().connectPanel).toHaveBeenCalledTimes(1);
    act(() => hook.result.current.pause());
    await advance(30000);
    expect(hook.result.current.state).toBe("paused");
    expect(store.getState().connectPanel).toHaveBeenCalledTimes(1);
  });

  it("auto-connects silently on mount to an already-authorized browser ESP32-C3 port and stops polling once verified", async () => {
    const officialPort: LuminaBoxSerialPort = {
      ...port(),
      getInfo: () => ({ usbVendorId: 0x303a, usbProductId: 0x1001 }),
    };
    const getPorts = vi.fn(async () => [officialPort]);
    const requestPort = vi.fn();
    vi.mocked(getLuminaBoxSerialApi).mockReturnValue({ requestPort, getPorts });

    const hook = renderHook(() => useLuminaBoxDeviceConnection(false));
    await advance(1);
    expect(store.getState().connectPanel).toHaveBeenCalledWith(officialPort);
    expect(requestPort).not.toHaveBeenCalled();

    // Confirm real panel frame -> connected state must stop polling getPorts().
    act(() => store.setState({
      panelFrame: {
        id: 1, boot: "d885ac5df138-12345678", rev: 1, loc: 0x101,
        busy: false, cal: 7, result: "view", pixels: "00".repeat(1024), receivedAt: Date.now(),
      },
    }));
    const callsAfterConnect = getPorts.mock.calls.length;
    await advance(3000);
    expect(hook.result.current.state).toBe("connected");
    expect(getPorts.mock.calls.length).toBe(callsAfterConnect);
  });

  it("reacts immediately to Web Serial USB connect/disconnect hot-plug events and cleans up listeners on unmount", async () => {
    const listeners = new Map<string, Set<EventListenerOrEventListenerObject>>();
    const addEventListener = vi.fn((type: string, listener: EventListenerOrEventListenerObject) => {
      const bucket = listeners.get(type) ?? new Set();
      bucket.add(listener);
      listeners.set(type, bucket);
    });
    const removeEventListener = vi.fn((type: string, listener: EventListenerOrEventListenerObject) => {
      listeners.get(type)?.delete(listener);
    });
    const emit = (type: string) => {
      for (const listener of listeners.get(type) ?? []) {
        if (typeof listener === "function") listener(new Event(type));
        else listener.handleEvent(new Event(type));
      }
    };

    let ports: LuminaBoxSerialPort[] = [];
    const officialPort: LuminaBoxSerialPort = {
      ...port(),
      getInfo: () => ({ usbVendorId: 0x303a, usbProductId: 0x1001 }),
    };
    const requestPort = vi.fn();
    vi.mocked(getLuminaBoxSerialApi).mockReturnValue({
      requestPort,
      getPorts: async () => ports,
      addEventListener,
      removeEventListener,
    });

    const hook = renderHook(() => useLuminaBoxDeviceConnection(false));
    await advance(1);
    expect(hook.result.current.state).toBe("authorize");
    expect(addEventListener).toHaveBeenCalledWith("connect", expect.any(Function));
    expect(addEventListener).toHaveBeenCalledWith("disconnect", expect.any(Function));

    // Hot-plug the authorized Lumina Box and dispatch Web Serial "connect" event -> connects in 120ms (not 1500ms).
    ports = [officialPort];
    act(() => emit("connect"));
    await advance(150);
    expect(store.getState().connectPanel).toHaveBeenCalledWith(officialPort);
    expect(requestPort).not.toHaveBeenCalled();

    // Unmount cleanly removes both USB listeners.
    hook.unmount();
    expect(removeEventListener).toHaveBeenCalledWith("connect", expect.any(Function));
    expect(removeEventListener).toHaveBeenCalledWith("disconnect", expect.any(Function));
    expect(listeners.get("connect")?.size ?? 0).toBe(0);
    expect(listeners.get("disconnect")?.size ?? 0).toBe(0);
  });

  it("filters out unrelated COM ports (Google/Razer) and auto-connects the official ESP32-C3 (0x303a:0x1001) without requestPort", async () => {
    const com4Google: LuminaBoxSerialPort = { ...port(), getInfo: () => ({ usbVendorId: 0x18d1, usbProductId: 0x2d04 }) };
    const com5Razer: LuminaBoxSerialPort = { ...port(), getInfo: () => ({ usbVendorId: 0x1532, usbProductId: 0x052c }) };
    const com12Box: LuminaBoxSerialPort = { ...port(), getInfo: () => ({ usbVendorId: 0x303a, usbProductId: 0x1001 }) };
    const requestPort = vi.fn();
    vi.mocked(getLuminaBoxSerialApi).mockReturnValue({
      discovery: "native",
      requestPort,
      getPorts: async () => [com4Google, com5Razer, com12Box],
    });

    const hook = renderHook(() => useLuminaBoxDeviceConnection(false));
    await advance(1);
    expect(store.getState().connectPanel).toHaveBeenCalledTimes(1);
    expect(store.getState().connectPanel).toHaveBeenCalledWith(com12Box);
    expect(requestPort).not.toHaveBeenCalled();
    expect(hook.result.current.state).toBe("connecting");
  });

  it("never re-grabs after manual disconnect (pause) even on USB hot-plug events, until user explicitly resumes", async () => {
    const listeners = new Map<string, Set<EventListenerOrEventListenerObject>>();
    const officialPort: LuminaBoxSerialPort = {
      ...port(),
      getInfo: () => ({ usbVendorId: 0x303a, usbProductId: 0x1001 }),
    };
    vi.mocked(getLuminaBoxSerialApi).mockReturnValue({
      requestPort: vi.fn(),
      getPorts: async () => [officialPort],
      addEventListener: (type, listener) => {
        const bucket = listeners.get(type) ?? new Set();
        bucket.add(listener);
        listeners.set(type, bucket);
      },
      removeEventListener: (type, listener) => {
        listeners.get(type)?.delete(listener);
      },
    });

    const hook = renderHook(() => useLuminaBoxDeviceConnection(false));
    await advance(1);
    expect(store.getState().connectPanel).toHaveBeenCalledTimes(1);

    // User clicks Disconnect -> pause() disconnects and strips hot-plug listeners.
    act(() => hook.result.current.pause());
    expect(store.getState().disconnect).toHaveBeenCalledTimes(1);
    expect(hook.result.current.state).toBe("paused");
    expect(listeners.get("connect")?.size ?? 0).toBe(0);

    // Waiting 30s must never reconnect.
    await advance(30000);
    expect(store.getState().connectPanel).toHaveBeenCalledTimes(1);

    // User clicks Connect -> resume() silently reconnects without opening a picker.
    act(() => hook.result.current.resume());
    await advance(1);
    expect(store.getState().connectPanel).toHaveBeenCalledTimes(2);
    expect(store.getState().connectPanel).toHaveBeenLastCalledWith(officialPort);
  });
});
