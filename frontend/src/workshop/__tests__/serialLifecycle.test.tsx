import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HardwareConnectBar } from "../v3/HardwareConnectBar";
import { WorkshopPanel } from "../WorkshopPanel";
import { workshopV3Runtime } from "../v3/loader";
import { ensureWorkshopV3Bootstrapped } from "../v3/bootstrap";
import { WorkshopSerialCoordinator, workshopSerialCoordinator } from "../serial/serialBridge";
import { HELLO_RETRY_DELAY_MS, HELLO_TIMEOUT_MS, HelloStreamDecoder } from "../serial/helloProtocol";
import type { DesktopSerialIpcBridge } from "../serial/types";
import { WebSerialLeaseController } from "../serial/webSerialAdapter";

afterEach(async () => {
  cleanup();
  await workshopV3Runtime.dispose("lab.reader");
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function desktop() {
  const ok = async () => ({ status: "ok" });
  const unsubscribe = vi.fn();
  let emit: Parameters<DesktopSerialIpcBridge["subscribeLease"]>[1] | undefined;
  const bridge: DesktopSerialIpcBridge = {
    status: async () => ({ status: "ready" }),
    requestLease: async () => ({ status: "leased", leaseHandle: "test-lease" }),
    subscribeLease: (_, listener) => {
      emit = listener;
      return unsubscribe;
    },
    open: async () => {
      emit?.({ generation: 1, type: "data", data: Uint8Array.of(255, 0) });
      return ok();
    },
    write: ok, close: ok, handoff: ok, resumeLease: ok,
  };
  vi.stubGlobal("electronAPI", { serial: bridge });
  return { bridge, unsubscribe, coordinator: new WorkshopSerialCoordinator() };
}

it("captures data during native open and shares the failing close promise", async () => {
  const { bridge, coordinator, unsubscribe } = desktop();
  bridge.close = vi.fn(async () => ({ status: "error", error: "port_faulted_worker_stuck" }));
  const result = await coordinator.connectDirect("meter");
  if (result.status !== "connected") throw Error(result.status);
  const onData = vi.fn();
  result.lease.subscribe(onData);
  await Promise.resolve();
  expect(onData).toHaveBeenCalledWith({ type: "data", data: Uint8Array.of(255, 0) });
  const closing = result.lease.close();
  expect(result.lease.close()).toBe(closing);
  await expect(closing).rejects.toThrow("port_faulted_worker_stuck");
  expect(bridge.close).toHaveBeenCalledOnce();
  expect(unsubscribe).toHaveBeenCalledOnce();
});

it("detaches the native listener on failed open", async () => {
  const { bridge, coordinator, unsubscribe } = desktop();
  bridge.open = async () => ({ status: "error", error: "serial_port_busy" });
  expect(await coordinator.connectDirect("meter")).toEqual({ status: "error", error: "serial_port_busy" });
  expect(unsubscribe).toHaveBeenCalledOnce();
});

it("surfaces a failed release after the 2500 ms probe deadline", async () => {
  vi.useFakeTimers();
  const { bridge, coordinator } = desktop();
  bridge.open = async () => ({ status: "ok" });
  bridge.close = vi.fn(async () => ({ status: "error", error: "port_faulted_worker_stuck" }));
  const probe = coordinator.identifyHardwareOnDemand();
  expect(HELLO_TIMEOUT_MS).toBe(2500);
  await vi.advanceTimersByTimeAsync(2499);
  expect(bridge.close).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(1);
  expect(await probe).toEqual({ status: "error", error: "port_faulted_worker_stuck" });
});

it("skips CH340/CP2102 reset garbage bytes and completes handshake within an 800 ms response delay", async () => {
  vi.useFakeTimers();
  const { bridge, coordinator } = desktop();
  let emit: Parameters<DesktopSerialIpcBridge["subscribeLease"]>[1] | undefined;
  bridge.subscribeLease = (_, l) => { emit = l; return () => {}; };
  bridge.open = async () => ({ status: "ok" });
  const writeSpy = vi.fn(async (_h: string, bytes: Uint8Array) => {
    const req = JSON.parse(new TextDecoder().decode(bytes)) as { challenge: string };
    // Immediate CH340 DTR/RTS boot reset noise (non-UTF-8 lines + empty line).
    emit?.({ generation: 1, type: "data", data: new Uint8Array([0xff, 0xfe, 0x80, 0x0d, 0x0a, 0x0a]) });
    setTimeout(() => {
      const ack = new TextEncoder().encode(JSON.stringify({
        protocol: "lumina.hardware.hello",
        version: 1,
        type: "hello_ack",
        challenge: req.challenge,
        device_model: "lumina.box-ch340",
        plugin_id: "lumina.box",
      }) + "\n");
      const withInlineGarbage = new Uint8Array(3 + ack.byteLength);
      withInlineGarbage.set([0xf8, 0x00, 0xff], 0);
      withInlineGarbage.set(ack, 3);
      emit?.({ generation: 1, type: "data", data: withInlineGarbage });
    }, 800);
    return { status: "ok" as const };
  });
  bridge.write = writeSpy;

  const probe = coordinator.identifyHardwareOnDemand({ conflictWindowMs: 5 });
  await vi.advanceTimersByTimeAsync(820);
  const outcome = await probe;
  expect(writeSpy).toHaveBeenCalledTimes(1);
  expect(outcome.status).toBe("identified");
  if (outcome.status === "identified") {
    expect(outcome.identity).toEqual({
      deviceModel: "lumina.box-ch340",
      pluginIdHint: "lumina.box",
    });
    await outcome.release();
  }
});

it("retries once after MCU boot reset drops the initial hello write and still rejects malformed hello frames", async () => {
  vi.useFakeTimers();
  const { bridge, coordinator } = desktop();
  let emit: Parameters<DesktopSerialIpcBridge["subscribeLease"]>[1] | undefined;
  bridge.subscribeLease = (_, l) => { emit = l; return () => {}; };
  bridge.open = async () => ({ status: "ok" });
  let writes = 0;
  bridge.write = async (_h, bytes) => {
    writes += 1;
    if (writes === 2) {
      const req = JSON.parse(new TextDecoder().decode(bytes)) as { challenge: string };
      const ack = new TextEncoder().encode(JSON.stringify({
        protocol: "lumina.hardware.hello",
        version: 1,
        type: "hello_ack",
        challenge: req.challenge,
        device_model: "lumina.box-cp2102",
      }) + "\n");
      setTimeout(() => emit?.({ generation: 1, type: "data", data: ack }), 50);
    }
    return { status: "ok" };
  };

  const probe = coordinator.identifyHardwareOnDemand({ conflictWindowMs: 5 });
  await vi.advanceTimersByTimeAsync(HELLO_RETRY_DELAY_MS + 70);
  const outcome = await probe;
  expect(writes).toBe(2);
  expect(outcome.status).toBe("identified");
  if (outcome.status === "identified") {
    expect(outcome.identity.deviceModel).toBe("lumina.box-cp2102");
    await outcome.release();
  }

  const badDecoder = new HelloStreamDecoder("d".repeat(32));
  const malformedHello = new TextEncoder().encode(
    '{"protocol":"lumina.hardware.hello","version":99,"type":"hello_ack"}\n',
  );
  expect(badDecoder.feed(malformedHello)).toEqual({ status: "error", reason: "invalid_protocol" });
});

it("shares Web Serial close and propagates port.close rejection", async () => {
  const port = {
    open: async () => {}, readable: null, writable: null,
    close: vi.fn(async () => { throw Error("still locked"); }),
  };
  const controller = new WebSerialLeaseController(port, "meter", 1);
  await controller.openPort();
  const lease = controller.createHandle();
  const closing = lease.close();
  expect(lease.close()).toBe(closing);
  await expect(closing).rejects.toThrow("still locked");
  expect(port.close).toHaveBeenCalledOnce();
});

it("keeps long business frames after hello_ack outside the probe budget", () => {
  const ack = new TextEncoder().encode(JSON.stringify({
    protocol: "lumina.hardware.hello", version: 1, type: "hello_ack",
    challenge: "token", device_model: "lab.meter",
  }) + "\n");
  const tail = new Uint8Array(8192).fill(255);
  tail[0] = 123;
  const decoder = new HelloStreamDecoder("token");
  const result = decoder.feed(Uint8Array.from([...ack, ...tail]));
  expect(result.status).toBe("identified");
  if (result.status === "identified") expect(result.trailingBytes).toEqual(tail);
  expect(decoder.hasPendingPartialProtocolFrame()).toBe(false);
});

it("reports a failed probe release instead of offering to reconnect", async () => {
  vi.spyOn(workshopSerialCoordinator, "detectTransport").mockResolvedValue({ transport: "desktop-native" });
  vi.spyOn(workshopSerialCoordinator, "identifyHardwareOnDemand").mockResolvedValue({
    status: "identified", identity: { deviceModel: "lab.reader", pluginIdHint: null },
    displayLabel: "Meter", handoffTo: vi.fn(), release: vi.fn().mockRejectedValue(Error("locked")),
  });
  vi.stubGlobal("fetch", async () => Response.json({ verified: true, index: { modules: [] } }));
  render(<HardwareConnectBar language="zh" />);
  const identify = screen.getByRole("button", { name: "连接 / 识别测色硬件" });
  await waitFor(() => expect(identify).toBeEnabled());
  fireEvent.click(identify);
  expect(await screen.findByRole("status")).toHaveTextContent("串口未能正常关闭");
});

it("selects an installed serial plugin without hardwareMatch, then requests the port in the click without hello", async () => {
  await ensureWorkshopV3Bootstrapped();
  const write = vi.fn();
  const requestPort = vi.fn(async () => ({
    open: async () => {}, close: async () => {},
    readable: null, writable: new WritableStream({ write }),
  }));
  vi.stubGlobal("isSecureContext", true);
  vi.stubGlobal("navigator", { serial: { requestPort } });
  const installed = {
    version: "1.0.0", source: "registry", enabled: true, intact: true,
    package_sha256: "digest", manifest_sha256: "manifest", entry: "reader.mjs",
  };
  const plugins = ["lab.reader", "lab.other"];
  const catalog = {
    verified: true,
    installed: Object.fromEntries(plugins.map(id => [id, { ...installed, module_id: id }])),
    index: { modules: plugins.map(moduleId => ({
      moduleId,
      versions: [{
        version: "1.0.0", state: "active", sha256: "digest", manifestSha256: "manifest",
        requiredCapabilities: moduleId === "lab.reader" ? ["serial"] : ["ui"],
      }],
    })) },
  };
  const fetchCatalog = vi.fn(async () => Response.json(catalog));
  vi.stubGlobal("fetch", fetchCatalog);
  const onSerialLease = vi.fn();
  const activate = workshopV3Runtime.activate.bind(workshopV3Runtime);
  const activateSpy = vi.spyOn(workshopV3Runtime, "activate").mockImplementation(manifest =>
    activate(manifest, { moduleLoader: async () => ({ activate() {}, onSerialLease }) }),
  );
  const api = {
    listModules: async () => ({ modules: [] }),
    getCatalog: async () => ({ source: "cache", modules: [] }),
  };
  render(<WorkshopPanel api={api as never} runtimeMode="browser-restricted" />);
  fireEvent.click(screen.getByRole("button", { name: /连接测色硬件|Connect Colorimeter/i }));
  const choose = await screen.findByRole("button", { name: "选择已装串口插件" });
  await waitFor(() => expect(choose).toBeEnabled());
  for (let attempt = 0; attempt < 2; attempt++) {
    fireEvent.click(choose);
    const plugin = await screen.findByRole("button", { name: /lab.reader v1.0.0/ });
    expect(screen.queryByRole("button", { name: /lab.other/ })).toBeNull();
    fireEvent.click(plugin);
    await waitFor(() => expect(choose).toBeEnabled());
  }
  expect(activateSpy).toHaveBeenCalledOnce();
  expect(workshopV3Runtime.getActiveInstance("lab.reader")?.manifest.entry).toBe("reader.mjs");
  expect(requestPort).not.toHaveBeenCalled();
  fetchCatalog.mockClear();
  fireEvent.click(screen.getByRole("button", { name: "已知插件，直接连接" }));
  // requestPort() runs synchronously inside the user click gesture before post-selection verification fetch.
  expect(requestPort).toHaveBeenCalledOnce();
  expect(fetchCatalog).not.toHaveBeenCalled();
  await waitFor(() => expect(onSerialLease).toHaveBeenCalledOnce());
  expect(fetchCatalog).toHaveBeenCalledOnce();
  expect(write).not.toHaveBeenCalled();
});

it("blocks Web direct connect and closes port if plugin is disabled after selection (P0)", async () => {
  await ensureWorkshopV3Bootstrapped();
  const close = vi.fn(async () => {});
  const requestPort = vi.fn(async () => ({
    open: async () => {}, close, readable: null, writable: null,
  }));
  vi.stubGlobal("isSecureContext", true);
  vi.stubGlobal("navigator", { serial: { requestPort } });
  let enabled = true;
  const makeCatalog = () => ({
    verified: true,
    installed: {
      "lab.reader": {
        module_id: "lab.reader", version: "1.0.0", source: "registry", enabled,
        entry: "reader.mjs",
      },
    },
    index: {
      modules: [{
        moduleId: "lab.reader",
        versions: [{
          version: "1.0.0", state: "active", sha256: "digest", manifestSha256: "manifest",
          requiredCapabilities: ["serial"],
        }],
      }],
    },
  });
  vi.stubGlobal("fetch", vi.fn(async () => Response.json(makeCatalog())));
  const onSerialLease = vi.fn();
  const activate = workshopV3Runtime.activate.bind(workshopV3Runtime);
  vi.spyOn(workshopV3Runtime, "activate").mockImplementation(manifest =>
    activate(manifest, { moduleLoader: async () => ({ activate() {}, onSerialLease }) }),
  );
  const api = { listModules: async () => ({ modules: [] }), getCatalog: async () => ({ source: "cache", modules: [] }) };
  render(<WorkshopPanel api={api as never} runtimeMode="browser-restricted" />);
  fireEvent.click(screen.getByRole("button", { name: /连接测色硬件|Connect Colorimeter/i }));
  const choose = await screen.findByRole("button", { name: "选择已装串口插件" });
  await waitFor(() => expect(choose).toBeEnabled());
  fireEvent.click(choose);
  fireEvent.click(await screen.findByRole("button", { name: /lab.reader v1.0.0/ }));
  await waitFor(() => expect(screen.getByRole("button", { name: "已知插件，直接连接" })).toBeEnabled());

  enabled = false;
  fireEvent.click(screen.getByRole("button", { name: "已知插件，直接连接" }));
  expect(requestPort).toHaveBeenCalledOnce();
  await waitFor(() => expect(close).toHaveBeenCalledOnce());
  expect(onSerialLease).not.toHaveBeenCalled();
  expect(workshopV3Runtime.getActiveInstance("lab.reader")).toBeNull();
});

it("closes stale direct-connect port if panel unmounts while open is pending (P1-1)", async () => {
  await ensureWorkshopV3Bootstrapped();
  let resolveOpen!: () => void;
  const close = vi.fn(async () => {});
  const requestPort = vi.fn(async () => ({
    open: () => new Promise<void>((r) => { resolveOpen = r; }),
    close, readable: null, writable: null,
  }));
  vi.stubGlobal("isSecureContext", true);
  vi.stubGlobal("navigator", { serial: { requestPort } });
  const catalog = {
    verified: true,
    installed: {
      "lab.reader": {
        module_id: "lab.reader", version: "1.0.0", source: "registry", enabled: true, intact: true,
        package_sha256: "digest", manifest_sha256: "manifest", entry: "reader.mjs",
      },
    },
    index: {
      modules: [{
        moduleId: "lab.reader",
        versions: [{
          version: "1.0.0", state: "active", sha256: "digest", manifestSha256: "manifest",
          requiredCapabilities: ["serial"],
        }],
      }],
    },
  };
  vi.stubGlobal("fetch", vi.fn(async () => Response.json(catalog)));
  const onSerialLease = vi.fn();
  const activate = workshopV3Runtime.activate.bind(workshopV3Runtime);
  vi.spyOn(workshopV3Runtime, "activate").mockImplementation(manifest =>
    activate(manifest, { moduleLoader: async () => ({ activate() {}, onSerialLease }) }),
  );
  const api = { listModules: async () => ({ modules: [] }), getCatalog: async () => ({ source: "cache", modules: [] }) };
  const view = render(<WorkshopPanel api={api as never} runtimeMode="browser-restricted" />);
  fireEvent.click(screen.getByRole("button", { name: /连接测色硬件|Connect Colorimeter/i }));
  const choose = await screen.findByRole("button", { name: "选择已装串口插件" });
  await waitFor(() => expect(choose).toBeEnabled());
  fireEvent.click(choose);
  fireEvent.click(await screen.findByRole("button", { name: /lab.reader v1.0.0/ }));
  await waitFor(() => expect(screen.getByRole("button", { name: "已知插件，直接连接" })).toBeEnabled());

  fireEvent.click(screen.getByRole("button", { name: "已知插件，直接连接" }));
  await waitFor(() => expect(resolveOpen).toBeDefined());
  view.unmount();
  resolveOpen();
  await waitFor(() => expect(close).toHaveBeenCalledOnce());
  expect(onSerialLease).not.toHaveBeenCalled();
});

it("hands off >8 KiB post-ACK business payload intact on both desktop and Web Serial (P1-2)", async () => {
  const { bridge, coordinator } = desktop();
  const payload = new Uint8Array(10000).fill(0xab);
  let emit: Parameters<DesktopSerialIpcBridge["subscribeLease"]>[1] | undefined;
  bridge.subscribeLease = (_, l) => { emit = l; return () => {}; };
  bridge.open = async () => ({ status: "ok" });
  bridge.write = async (_h, bytes) => {
    const req = JSON.parse(new TextDecoder().decode(bytes)) as { challenge: string };
    const ack = new TextEncoder().encode(JSON.stringify({
      protocol: "lumina.hardware.hello", version: 1, type: "hello_ack",
      challenge: req.challenge, device_model: "lab.meter",
    }) + "\n");
    emit?.({ generation: 1, type: "data", data: Uint8Array.from([...ack, ...payload]) });
    return { status: "ok" };
  };
  bridge.handoff = async () => ({ status: "ok", leaseHandle: "next-lease", generation: 2 });
  const outcome = await coordinator.identifyHardwareOnDemand({ conflictWindowMs: 5 });
  expect(outcome.status).toBe("identified");
  if (outcome.status !== "identified") return;
  const handed = await outcome.handoffTo("plugin-1");
  const received: number[] = [];
  handed.subscribe((ev) => { if (ev.type === "data") received.push(...ev.data); });
  await Promise.resolve();
  expect(received.length).toBe(10000);
  expect(received[0]).toBe(0xab);

  const webCtrl = new WebSerialLeaseController({
    open: async () => {}, close: async () => {}, readable: null, writable: null,
  }, "probe", 1);
  await webCtrl.openPort();
  const nextWeb = webCtrl.createHandle().handoffTo("plugin-2", payload);
  expect(nextWeb.isOpen).toBe(true);
  const webGot: number[] = [];
  nextWeb.subscribe((ev) => { if (ev.type === "data") webGot.push(...ev.data); });
  await Promise.resolve();
  expect(webGot.length).toBe(10000);
});

it("catches short split second conflicting hello_ack across 25 ms conflict window (P1-3)", async () => {
  vi.useFakeTimers();
  const { bridge, coordinator } = desktop();
  let emit: Parameters<DesktopSerialIpcBridge["subscribeLease"]>[1] | undefined;
  bridge.subscribeLease = (_, l) => { emit = l; return () => {}; };
  bridge.open = async () => ({ status: "ok" });
  bridge.write = async (_h, bytes) => {
    const req = JSON.parse(new TextDecoder().decode(bytes)) as { challenge: string };
    const enc = new TextEncoder();
    const ackA = enc.encode(JSON.stringify({
      protocol: "lumina.hardware.hello", version: 1, type: "hello_ack",
      challenge: req.challenge, device_model: "lab.a",
    }) + "\n");
    const ackB = enc.encode(JSON.stringify({
      protocol: "lumina.hardware.hello", version: 1, type: "hello_ack",
      challenge: req.challenge, device_model: "lab.b",
    }) + "\n");
    emit?.({ generation: 1, type: "data", data: ackA });
    setTimeout(() => emit?.({ generation: 1, type: "data", data: ackB.slice(0, 16) }), 4);
    setTimeout(() => emit?.({ generation: 1, type: "data", data: ackB.slice(16) }), 45);
    return { status: "ok" };
  };
  const probe = coordinator.identifyHardwareOnDemand();
  await vi.advanceTimersByTimeAsync(60);
  expect(await probe).toEqual({ status: "unidentified", reason: "conflicting_response" });
});

it("closes newly handed-off desktop handle if release races with handoff (P1-4)", async () => {
  const { bridge, coordinator } = desktop();
  let emit: Parameters<DesktopSerialIpcBridge["subscribeLease"]>[1] | undefined;
  bridge.subscribeLease = (_, l) => { emit = l; return () => {}; };
  bridge.open = async () => ({ status: "ok" });
  bridge.write = async (_h, bytes) => {
    const req = JSON.parse(new TextDecoder().decode(bytes)) as { challenge: string };
    const ack = new TextEncoder().encode(JSON.stringify({
      protocol: "lumina.hardware.hello", version: 1, type: "hello_ack",
      challenge: req.challenge, device_model: "lab.meter",
    }) + "\n");
    emit?.({ generation: 1, type: "data", data: ack });
    return { status: "ok" };
  };
  let resolveHandoff!: (v: { status: "ok"; leaseHandle: string; generation: number }) => void;
  bridge.handoff = () => new Promise((r) => { resolveHandoff = r; });
  const closedHandles: string[] = [];
  bridge.close = vi.fn(async (h) => {
    closedHandles.push(h);
    // Simulate main already having swapped test-lease -> new-lease-2 before release arrived.
    return h === "test-lease" ? { status: "error", error: "invalid_lease" } : { status: "ok" };
  });
  const outcome = await coordinator.identifyHardwareOnDemand({ conflictWindowMs: 5 });
  expect(outcome.status).toBe("identified");
  if (outcome.status !== "identified") return;
  const handoffP = outcome.handoffTo("plugin-1");
  await Promise.resolve();
  const releaseP = outcome.release();
  resolveHandoff({ status: "ok", leaseHandle: "new-lease-2", generation: 2 });
  await expect(handoffP).rejects.toThrow("invalid_lease");
  await releaseP;
  expect(closedHandles).toEqual(["test-lease", "new-lease-2"]);
});

it("preserves Web Serial FIFO ordering and queued prefix on immediate unsubscribe (P1-5)", async () => {
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const readable = new ReadableStream<Uint8Array>({ start(c) { controller = c; } });
  const webCtrl = new WebSerialLeaseController({
    open: async () => {}, close: async () => {}, readable, writable: null,
  }, "probe", 1);
  await webCtrl.openPort();
  const handle = webCtrl.createHandle().handoffTo("plugin-1", Uint8Array.of(0x61)); // 'a'
  // Subscribe then immediately unsubscribe before microtask drains -> prefix stays queued.
  const first = vi.fn();
  const unsub1 = handle.subscribe(first);
  unsub1();
  await Promise.resolve();
  expect(first).not.toHaveBeenCalled();

  // Enqueue 'b' and subscribe in the same turn -> must deliver 'a' before 'b'.
  const got: number[] = [];
  handle.subscribe((ev) => { if (ev.type === "data") got.push(...ev.data); });
  controller.enqueue(Uint8Array.of(0x62)); // 'b'
  await new Promise((r) => setTimeout(r, 10));
  expect(got).toEqual([0x61, 0x62]);
  await handle.close();
});

it("surfaces port_faulted_worker_stuck during probe and resumeLease failure cleanly (P1-6)", async () => {
  const { bridge, coordinator } = desktop();
  let emit: Parameters<DesktopSerialIpcBridge["subscribeLease"]>[1] | undefined;
  const unsub = vi.fn();
  bridge.subscribeLease = (_, l) => { emit = l; return unsub; };
  bridge.open = async () => ({ status: "ok" });
  bridge.write = async () => {
    emit?.({ generation: 1, type: "closed", reason: "port_faulted_worker_stuck" });
    return { status: "ok" };
  };
  expect(await coordinator.identifyHardwareOnDemand()).toEqual({
    status: "error", error: "port_faulted_worker_stuck",
  });

  bridge.write = async (_h, bytes) => {
    const req = JSON.parse(new TextDecoder().decode(bytes)) as { challenge: string };
    const ack = new TextEncoder().encode(JSON.stringify({
      protocol: "lumina.hardware.hello", version: 1, type: "hello_ack",
      challenge: req.challenge, device_model: "lab.meter",
    }) + "\n");
    emit?.({ generation: 1, type: "data", data: ack });
    return { status: "ok" };
  };
  bridge.handoff = async () => ({ status: "ok", leaseHandle: "next-2", generation: 2 });
  bridge.resumeLease = async () => ({ status: "error", error: "invalid_lease" });
  const outcome = await coordinator.identifyHardwareOnDemand({ conflictWindowMs: 5 });
  expect(outcome.status).toBe("identified");
  if (outcome.status !== "identified") return;
  const handed = await outcome.handoffTo("plugin-1");
  const events: string[] = [];
  handed.subscribe((ev) => events.push(ev.type));
  await waitFor(() => expect(events).toContain("closed"));
  expect(events).toContain("error");
  expect(handed.isOpen).toBe(false);
});

it("filters unsigned non-registry local packages from direct plugin chooser (P2-1)", async () => {
  vi.spyOn(workshopSerialCoordinator, "detectTransport").mockResolvedValue({ transport: "desktop-native" });
  vi.stubGlobal("fetch", async () => Response.json({
    verified: false,
    index: null,
    installed: {
      "lab.local": {
        module_id: "lab.local", version: "1.0.0", source: "local", enabled: true, intact: true,
        package_sha256: "digest", manifest_sha256: "manifest", required_capabilities: ["serial"],
      },
    },
  }));
  render(<HardwareConnectBar language="zh" onSelectDirect={vi.fn()} />);
  const choose = screen.getByRole("button", { name: "选择已装串口插件" });
  await waitFor(() => expect(choose).toBeEnabled());
  fireEvent.click(choose);
  expect(await screen.findByRole("status")).toHaveTextContent("没有可用的串口插件");
  expect(screen.queryByRole("button", { name: /lab.local/ })).toBeNull();
});

it("blocks direct connect when serial capability is dropped (R2 P0)", async () => {
  await ensureWorkshopV3Bootstrapped();
  const close = vi.fn(async () => {});
  const requestPort = vi.fn(async () => ({ open: async () => {}, close, readable: null, writable: null }));
  vi.stubGlobal("isSecureContext", true);
  vi.stubGlobal("navigator", { serial: { requestPort } });
  let mode: "ok" | "no-serial" = "ok";
  const makeCatalog = () => ({
    verified: true,
    installed: {
      "lab.reader": {
        module_id: "lab.reader", version: "1.0.0",
        source: "registry",
        enabled: true,
        entry: "reader.mjs",
        required_capabilities: mode === "no-serial" ? [] : ["serial"],
      },
    },
    index: {
      modules: [{
        moduleId: "lab.reader",
        versions: [{
          version: "1.0.0", state: "active", sha256: "digest", manifestSha256: "manifest",
          requiredCapabilities: mode === "no-serial" ? [] : ["serial"],
        }],
      }],
    },
  });
  vi.stubGlobal("fetch", vi.fn(async () => Response.json(makeCatalog())));
  const onSerialLease = vi.fn();
  const activate = workshopV3Runtime.activate.bind(workshopV3Runtime);
  vi.spyOn(workshopV3Runtime, "activate").mockImplementation(manifest =>
    activate(manifest, { moduleLoader: async () => ({ activate() {}, onSerialLease }) }),
  );
  const api = { listModules: async () => ({ modules: [] }), getCatalog: async () => ({ source: "cache", modules: [] }) };
  render(<WorkshopPanel api={api as never} runtimeMode="browser-restricted" />);
  fireEvent.click(screen.getByRole("button", { name: /连接测色硬件|Connect Colorimeter/i }));
  const choose = await screen.findByRole("button", { name: "选择已装串口插件" });
  await waitFor(() => expect(choose).toBeEnabled());
  fireEvent.click(choose);
  fireEvent.click(await screen.findByRole("button", { name: /lab.reader v1.0.0/ }));
  await waitFor(() => expect(screen.getByRole("button", { name: "已知插件，直接连接" })).toBeEnabled());
  mode = "no-serial";
  fireEvent.click(screen.getByRole("button", { name: "已知插件，直接连接" }));
  await waitFor(() => expect(workshopV3Runtime.getActiveInstance("lab.reader")).toBeNull());
  expect(close).toHaveBeenCalledTimes(1);
  expect(onSerialLease).not.toHaveBeenCalled();
});

it("closes direct-connect port on verification fetch error, unmount, or port disconnect (R2 P1-A/B)", async () => {
  await ensureWorkshopV3Bootstrapped();
  let readableController: ReadableStreamDefaultController<Uint8Array> | null = null;
  let makeReadable = false;
  const close = vi.fn(async () => {});
  const requestPort = vi.fn(async () => ({
    open: async () => {},
    close,
    readable: makeReadable ? new ReadableStream<Uint8Array>({ start(c) { readableController = c; } }) : null,
    writable: null,
  }));
  vi.stubGlobal("isSecureContext", true);
  vi.stubGlobal("navigator", { serial: { requestPort } });
  const baseCatalog = {
    verified: true,
    installed: {
      "lab.reader": {
        module_id: "lab.reader", version: "1.0.0", source: "registry", enabled: true, intact: true,
        package_sha256: "digest", manifest_sha256: "manifest", entry: "reader.mjs", required_capabilities: ["serial"],
      },
    },
    index: {
      modules: [{
        moduleId: "lab.reader",
        versions: [{ version: "1.0.0", state: "active", sha256: "digest", manifestSha256: "manifest", requiredCapabilities: ["serial"] }],
      }],
    },
  };
  let fetchMode: "ok" | "reject" | "hang" | "disconnect" = "ok";
  let resolveFetch!: (r: Response) => void;
  vi.stubGlobal("fetch", vi.fn(() => {
    if (fetchMode === "reject") return Promise.reject(new Error("network_down"));
    if (fetchMode === "hang") return new Promise<Response>((r) => { resolveFetch = r; });
    if (fetchMode === "disconnect") {
      readableController?.close();
      return new Promise<Response>((r) => setTimeout(() => r(Response.json(baseCatalog)), 10));
    }
    return Promise.resolve(Response.json(baseCatalog));
  }));
  const onSerialLease = vi.fn();
  const activate = workshopV3Runtime.activate.bind(workshopV3Runtime);
  vi.spyOn(workshopV3Runtime, "activate").mockImplementation(manifest =>
    activate(manifest, { moduleLoader: async () => ({ activate() {}, onSerialLease }) }),
  );
  const api = { listModules: async () => ({ modules: [] }), getCatalog: async () => ({ source: "cache", modules: [] }) };
  const view = render(<WorkshopPanel api={api as never} runtimeMode="browser-restricted" />);
  fireEvent.click(screen.getByRole("button", { name: /连接测色硬件|Connect Colorimeter/i }));
  const choose = await screen.findByRole("button", { name: "选择已装串口插件" });
  await waitFor(() => expect(choose).toBeEnabled());
  fireEvent.click(choose);
  fireEvent.click(await screen.findByRole("button", { name: /lab.reader v1.0.0/ }));
  await waitFor(() => expect(screen.getByRole("button", { name: "已知插件，直接连接" })).toBeEnabled());

  // 1) Verification fetch rejects -> port closed.
  fetchMode = "reject";
  fireEvent.click(screen.getByRole("button", { name: "已知插件，直接连接" }));
  await waitFor(() => expect(close).toHaveBeenCalledTimes(1));

  // 2) Port disconnects during verification -> not attached, error shown.
  makeReadable = true;
  fetchMode = "disconnect";
  fireEvent.click(screen.getByRole("button", { name: "已知插件，直接连接" }));
  await waitFor(() => expect(close).toHaveBeenCalledTimes(2));
  expect(onSerialLease).not.toHaveBeenCalled();

  // 3) Panel unmounts while verification fetch is hanging -> port closed immediately.
  makeReadable = false;
  fetchMode = "hang";
  fireEvent.click(screen.getByRole("button", { name: "已知插件，直接连接" }));
  await waitFor(() => expect(resolveFetch).toBeDefined());
  view.unmount();
  await waitFor(() => expect(close).toHaveBeenCalledTimes(3));
  resolveFetch(Response.json(baseCatalog));
  expect(onSerialLease).not.toHaveBeenCalled();
});

it("catches UTF-8 conflicting hello_ack while passing non-hello business payloads without LF (R2 P1-C/D)", async () => {
  vi.useFakeTimers();
  const { bridge, coordinator } = desktop();
  let emit: Parameters<DesktopSerialIpcBridge["subscribeLease"]>[1] | undefined;
  bridge.subscribeLease = (_, l) => { emit = l; return () => {}; };
  bridge.open = async () => ({ status: "ok" });
  const enc = new TextEncoder();

  // UTF-8 extra field in second conflicting hello_ack must still conflict.
  bridge.write = async (_h, bytes) => {
    const req = JSON.parse(new TextDecoder().decode(bytes)) as { challenge: string };
    const ackA = enc.encode(JSON.stringify({
      protocol: "lumina.hardware.hello", version: 1, type: "hello_ack",
      challenge: req.challenge, device_model: "lab.a",
    }) + "\n");
    const ackB = enc.encode(JSON.stringify({
      protocol: "lumina.hardware.hello", version: 1, type: "hello_ack",
      challenge: req.challenge, device_model: "lab.b", name: "蓝",
    }) + "\n");
    emit?.({ generation: 1, type: "data", data: Uint8Array.from([...ackA, ...ackB]) });
    return { status: "ok" };
  };
  const conflictP = coordinator.identifyHardwareOnDemand();
  await vi.advanceTimersByTimeAsync(30);
  expect(await conflictP).toEqual({ status: "unidentified", reason: "conflicting_response" });

  // Complete non-hello JSON without LF and non-JSON `{XYZ` must NOT conflict.
  for (const tailText of ['{"temperature":23}', "{XYZ"]) {
    bridge.write = async (_h, bytes) => {
      const req = JSON.parse(new TextDecoder().decode(bytes)) as { challenge: string };
      const ackA = enc.encode(JSON.stringify({
        protocol: "lumina.hardware.hello", version: 1, type: "hello_ack",
        challenge: req.challenge, device_model: "lab.a",
      }) + "\n");
      emit?.({ generation: 1, type: "data", data: Uint8Array.from([...ackA, ...enc.encode(tailText)]) });
      return { status: "ok" };
    };
    const okP = coordinator.identifyHardwareOnDemand();
    await vi.advanceTimersByTimeAsync(35);
    const out = await okP;
    expect(out.status).toBe("identified");
    if (out.status === "identified") await out.release();
  }
});

it("still closes native port once after resumeLease rejection and reclaims expired failed handoff (R2 P1-E / P2-A)", async () => {
  vi.useFakeTimers();
  const { bridge, coordinator } = desktop();
  let emit: Parameters<DesktopSerialIpcBridge["subscribeLease"]>[1] | undefined;
  bridge.subscribeLease = (_, l) => { emit = l; return () => {}; };
  bridge.open = async () => ({ status: "ok" });
  const closeSpy = vi.fn(async () => ({ status: "ok" }));
  bridge.close = closeSpy;
  bridge.write = async (_h, bytes) => {
    const req = JSON.parse(new TextDecoder().decode(bytes)) as { challenge: string };
    const ack = new TextEncoder().encode(JSON.stringify({
      protocol: "lumina.hardware.hello", version: 1, type: "hello_ack",
      challenge: req.challenge, device_model: "lab.meter",
    }) + "\n");
    emit?.({ generation: 1, type: "data", data: ack });
    return { status: "ok" };
  };

  // R2 P1-E: resumeLease rejects -> handle.close() must still invoke bridge.close once.
  bridge.handoff = async () => ({ status: "ok", leaseHandle: "next-resume-fail", generation: 2 });
  bridge.resumeLease = async () => { throw new Error("ipc_unavailable"); };
  const out1P = coordinator.identifyHardwareOnDemand({ conflictWindowMs: 5 });
  await vi.advanceTimersByTimeAsync(10);
  const res1 = await out1P;
  expect(res1.status).toBe("identified");
  if (res1.status !== "identified") return;
  const handed = await res1.handoffTo("plugin-1");
  handed.subscribe(() => {});
  await Promise.resolve();
  await Promise.resolve();
  await handed.close();
  expect(closeSpy).toHaveBeenCalledWith("next-resume-fail");

  // R2 P2-A: holdTimer expires while handoffTo is in flight and then fails -> auto closes lease.
  closeSpy.mockClear();
  let rejectHandoff!: (err: Error) => void;
  bridge.handoff = () => new Promise((_, rej) => { rejectHandoff = rej; });
  const out2P = coordinator.identifyHardwareOnDemand({ conflictWindowMs: 5, handoffHoldMs: 50 });
  await vi.advanceTimersByTimeAsync(10);
  const res2 = await out2P;
  expect(res2.status).toBe("identified");
  if (res2.status !== "identified") return;
  const h2 = res2.handoffTo("plugin-2");
  await vi.advanceTimersByTimeAsync(60);
  expect(closeSpy).not.toHaveBeenCalled();
  rejectHandoff(new Error("invalid_lease"));
  await expect(h2).rejects.toThrow("invalid_lease");
  expect(closeSpy).toHaveBeenCalledWith("test-lease");
});

it("queues offers through activation and keeps the desktop owner and pending capture across jobs", async () => {
  const { bridge } = desktop();
  const open = vi.spyOn(bridge, "open");
  const close = vi.spyOn(bridge, "close");
  const offers = vi.fn();
  const dispose = vi.fn();
  let host!: import("../v3/hostApi").V3PluginHostApi;
  let ready!: () => void;
  const wait = new Promise<void>(resolve => { ready = resolve; });
  const activate = vi.fn(async (api: typeof host) => {
    host = api;
    await wait;
  });
  let settle!: () => void;
  const pending = new Promise<void>(resolve => { settle = resolve; });
  const saved: import("../v3/hostApi").Measurement[] = [];
  const id = "lab.reader";
  const runtime = workshopV3Runtime;
  const activating = runtime.activate({
    manifestVersion: 3, id, version: "1.0.0", entry: "meter.js", source: "registry",
    nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" }, requiredCapabilities: ["serial", "materials"],
  }, {
    moduleLoader: async () => ({ activate, dispose, onJobOffer: offers }),
    fetchImpl: async (_, init) => {
      await pending;
      const payload = JSON.parse(String(init?.body));
      saved.push(payload);
      return Response.json({ status: "stored", source_scope: id, op_id: payload.op_id,
        record_id: "rec", revision: "v1", payload_hash: "h", target: payload.kind });
    },
  });
  await vi.waitFor(() => expect(activate).toHaveBeenCalledOnce());
  runtime.bindDesktopSerialOwner(id, "desktop-meter");
  const lease = await host.serial.connectDirect();
  expect(lease.ownerInstanceId).toBe("desktop-meter");
  const ref = { white: { id: "w", revision: "1" }, black: { id: "b", revision: "2" } };
  const first = { job_id: "A", kind: "backing_pair_create" } as const;
  const queued = runtime.dispatchJobOffer(id, first);
  await Promise.resolve();
  expect(offers).not.toHaveBeenCalled();
  ready();
  const key = await activating;
  await queued;
  const write = host.materials.submitMeasurement({
    ...runtime.getJobOffer(id)!, schema: "lumina.measurement/v1", source_scope: id, op_id: "op",
    captured_at: "2026-12-20T03:04:05Z", device: { model: id, transport: "usb" },
    optics: { unit: "reflectance_ratio", channel_kind: "bands", geometry: "45/0" },
    side: "white", backing: { thickness_mm: 3 }, specimen: { thickness_mm: 0, backing_slot: "white" },
    observations: [{ reflectance_ratio: [1.35] }],
  });
  const next = [
    { job_id: "B", kind: "backing_remeasure", side: "black", backing_ref: ref },
    { job_id: "C", kind: "material_capture", material: { name: "PLA" }, backing_ref: ref },
    { job_id: "D", kind: "recipe_validation", substrate: "white",
      layers: [{ material_id: "red", revision_id: "r", thickness_mm: 0.12 }] },
    null,
  ] satisfies (import("../v3/hostApi").MeasurementJobOffer | null)[];
  for (const offer of next) {
    await runtime.dispatchJobOffer(id, offer);
    if (offer?.job_id === "B") {
      settle();
      expect(await write).toMatchObject({ status: "stored" });
      expect(saved).toEqual([expect.objectContaining({ job_id: "A", kind: first.kind })]);
    }
    expect(runtime.getJobOffer(id)).toEqual(offer);
    expect(runtime.getActiveInstance(id)?.instanceKey).toBe(key);
    expect(host.serial.getActiveLeases()).toEqual([lease]);
    expect(lease.isOpen).toBe(true);
  }
  expect(offers.mock.calls.flat()).toEqual([first, ...next]);
  expect(activate).toHaveBeenCalledOnce();
  expect(dispose).not.toHaveBeenCalled();
  expect(open).toHaveBeenCalledOnce();
  expect(close).not.toHaveBeenCalled();
});
