import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HardwareConnectBar } from "../v3/HardwareConnectBar";
import { WorkshopPanel } from "../WorkshopPanel";
import { workshopV3Runtime } from "../v3/loader";
import { ensureWorkshopV3Bootstrapped } from "../v3/bootstrap";
import { WorkshopSerialCoordinator, workshopSerialCoordinator } from "../serial/serialBridge";
import { HELLO_TIMEOUT_MS, HelloStreamDecoder } from "../serial/helloProtocol";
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

it("surfaces a failed release after the 500 ms probe deadline", async () => {
  vi.useFakeTimers();
  const { bridge, coordinator } = desktop();
  bridge.open = async () => ({ status: "ok" });
  bridge.close = vi.fn(async () => ({ status: "error", error: "port_faulted_worker_stuck" }));
  const probe = coordinator.identifyHardwareOnDemand();
  expect(HELLO_TIMEOUT_MS).toBe(500);
  await vi.advanceTimersByTimeAsync(499);
  expect(bridge.close).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(1);
  expect(await probe).toEqual({ status: "error", error: "port_faulted_worker_stuck" });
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
  expect(requestPort).toHaveBeenCalledOnce();
  expect(fetchCatalog).not.toHaveBeenCalled();
  await waitFor(() => expect(onSerialLease).toHaveBeenCalledOnce());
  expect(write).not.toHaveBeenCalled();
});
