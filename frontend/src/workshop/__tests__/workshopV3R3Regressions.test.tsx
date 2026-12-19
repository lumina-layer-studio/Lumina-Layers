import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import {
  compareSemver,
  matchHardwareCandidatesLocally,
  type V3CatalogResponseDto,
} from "../v3/HardwareConnectBar";
import { WorkshopPanel } from "../WorkshopPanel";
import { workshopV3Runtime } from "../v3/loader";
import { workshopSerialCoordinator, WorkshopSerialCoordinator } from "../serial/serialBridge";
import { ConverterWorkshopFormSection } from "../v3/ConverterWorkshopFormSection";
import { useConverterStore } from "../../stores/converter";
import { ensureWorkshopV3Bootstrapped } from "../v3/bootstrap";
import { BUILTIN_FRAME_FORM_ID, BUILTIN_FRAME_PROVIDER_ID } from "../v3/builtin/frameReferencePlugin";
import type { DesktopSerialIpcBridge } from "../serial/types";

describe("Workshop v3 R3 Regressions (P0-01, P1-04, P1-05, P1-07, P1-10)", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    ensureWorkshopV3Bootstrapped();
  });

  afterEach(async () => {
    cleanup();
    globalThis.fetch = originalFetch;
    delete (window as unknown as { electronAPI?: unknown }).electronAPI;
    delete (navigator as unknown as { serial?: unknown }).serial;
    for (const inst of workshopV3Runtime.listActiveInstances()) {
      if (inst.manifest.id !== "builtin.picture-frame") {
        await workshopV3Runtime.dispose(inst.manifest.id);
      }
    }
    vi.restoreAllMocks();
  });

  // -------------------------------------------------------------------------
  // P1-07: Strict SemVer 2.0.0 & intact=false no-downgrade
  // -------------------------------------------------------------------------
  it("P1-07: enforces SemVer 2.0.0 precedence (1.0.0 > 1.0.0-rc.1) and blocks downgrade when intact=false", () => {
    expect(compareSemver("1.0.0", "1.0.0-rc.1")).toBeGreaterThan(0);
    expect(compareSemver("1.0.0-rc.1", "1.0.0")).toBeLessThan(0);
    expect(compareSemver("1.0.0-rc.2", "1.0.0-rc.1")).toBeGreaterThan(0);

    const catalog: V3CatalogResponseDto = {
      verified: true,
      last_verified_at: "2026-12-19T00:00:00Z",
      host_native_api: "1.0.0",
      host_lumina_version: "2.0.1",
      index: {
        schemaVersion: 3,
        sequence: 5,
        modules: [
          {
            moduleId: "lab.semver",
            publisher: "Lab",
            name: { "zh-CN": "SemVer", "en-US": "SemVer" },
            summary: { "zh-CN": "s", "en-US": "s" },
            versions: [
              {
                version: "1.0.0-rc.1",
                sha256: "a".repeat(64),
                manifestSha256: "b".repeat(64),
                nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
                luminaVersion: { min: "2.0.0" },
                requiredCapabilities: ["serial"],
                platforms: ["web"],
                hardwareMatch: { device_models: ["lab.m1"] },
                reviewScope: ["native-frontend", "hardware-match"],
                state: "active",
                revocation: null,
              },
              {
                version: "1.0.0",
                sha256: "c".repeat(64),
                manifestSha256: "d".repeat(64),
                nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
                luminaVersion: { min: "2.0.0" },
                requiredCapabilities: ["serial"],
                platforms: ["web"],
                hardwareMatch: { device_models: ["lab.m1"] },
                reviewScope: ["native-frontend", "hardware-match"],
                state: "active",
                revocation: null,
              },
            ],
          },
          {
            moduleId: "lab.damaged",
            publisher: "Lab",
            name: { "zh-CN": "Damaged", "en-US": "Damaged" },
            summary: { "zh-CN": "s", "en-US": "s" },
            versions: [
              {
                version: "1.0.0",
                sha256: "e".repeat(64),
                manifestSha256: "f".repeat(64),
                nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
                luminaVersion: { min: "2.0.0" },
                requiredCapabilities: ["serial"],
                platforms: ["web"],
                hardwareMatch: { device_models: ["lab.m1"] },
                reviewScope: ["native-frontend", "hardware-match"],
                state: "active",
                revocation: null,
              },
            ],
          },
        ],
      },
      installed: {
        "lab.damaged": {
          module_id: "lab.damaged",
          version: "2.0.0",
          source: "registry",
          enabled: true,
          intact: false,
          package_sha256: "x".repeat(64),
          manifest_sha256: "y".repeat(64),
        },
      },
    };

    const res = matchHardwareCandidatesLocally(catalog, "lab.m1", null, "web", true);
    expect(res.map((c) => c.module_id)).toEqual(["lab.semver"]);
    expect(res[0].version).toBe("1.0.0");
  });

  // -------------------------------------------------------------------------
  // P1-04 part 1: Web Streams cross-chunk conflicting hello_ack detection
  // -------------------------------------------------------------------------
  it("P1-04: rejects cross-chunk conflicting hello_ack across separate enqueues without leaking to business data", async () => {
    let streamController: ReadableStreamDefaultController<Uint8Array> | null = null;
    let closeCalls = 0;

    const readable = new ReadableStream<Uint8Array>({
      start(ctrl) {
        streamController = ctrl;
      },
    });
    const writable = new WritableStream<Uint8Array>({
      write(chunk) {
        const text = new TextDecoder().decode(chunk).trim();
        const req = JSON.parse(text) as { challenge: string };
        const ack1 = JSON.stringify({
          protocol: "lumina.hardware.hello",
          version: 1,
          type: "hello_ack",
          challenge: req.challenge,
          device_model: "lab.model-one",
        }) + "\n";
        const ack2 = JSON.stringify({
          protocol: "lumina.hardware.hello",
          version: 1,
          type: "hello_ack",
          challenge: req.challenge,
          device_model: "lab.model-two",
        }) + "\n";
        const enc = new TextEncoder();
        // Enqueue in TWO separate chunks (cross-chunk conflict!)
        streamController?.enqueue(enc.encode(ack1));
        setTimeout(() => {
          streamController?.enqueue(enc.encode(ack2));
        }, 5);
      },
    });

    const fakePort = {
      readable,
      writable,
      getInfo: () => ({ usbVendorId: 0x1234, usbProductId: 0x5678 }),
      open: async () => {},
      close: async () => {
        closeCalls += 1;
      },
    };
    Object.defineProperty(window, "isSecureContext", {
      configurable: true,
      value: true,
    });
    Object.defineProperty(navigator, "serial", {
      configurable: true,
      value: {
        requestPort: async () => fakePort,
      },
    });

    const coordinator = new WorkshopSerialCoordinator();
    const outcome = await coordinator.identifyHardwareOnDemand({
      conflictWindowMs: 30,
      timeoutMs: 1000,
    });
    expect(outcome.status).toBe("unidentified");
    if (outcome.status === "unidentified") {
      expect(outcome.reason).toBe("conflicting_response");
    }
    expect(closeCalls).toBe(1);
  });

  // -------------------------------------------------------------------------
  // P1-04 part 2: Desktop handoff zero-loss in-flight event drain (abc->def->ghi->jkl)
  // -------------------------------------------------------------------------
  it("P1-04: desktop handoff drains in-flight old-channel events without losing ghi (abcdefghijkl)", async () => {
    const enc = new TextEncoder();
    const dec = new TextDecoder();
    const listeners = new Map<string, Set<(payload: { generation: number; type: "data" | "closed" | "error"; data?: Uint8Array }) => void>>();
    const emit = (handle: string, payload: { generation: number; type: "data" | "closed" | "error"; data?: Uint8Array }) => {
      for (const fn of listeners.get(handle) ?? []) {
        fn(payload);
      }
    };

    const oldHandle = "old-handle-0000000000000001";
    const newHandle = "new-handle-0000000000000002";
    let queuedForResume: Uint8Array[] = [];

    const mockBridge: DesktopSerialIpcBridge = {
      status: async () => ({ status: "ready" }),
      requestProbeLease: async () => ({
        status: "leased",
        leaseHandle: oldHandle,
        ownerInstanceId: "host.hardware-probe",
        generation: 1,
        displayLabel: "Mock Meter",
      }),
      open: async () => ({ status: "ok" }),
      write: async (_h, bytes) => {
        const req = JSON.parse(dec.decode(bytes).trim()) as { challenge: string };
        const ack = JSON.stringify({
          protocol: "lumina.hardware.hello",
          version: 1,
          type: "hello_ack",
          challenge: req.challenge,
          device_model: "lab.meter-v1",
        });
        // Trailing `abc` right after ACK, followed by `def` before handoff
        queueMicrotask(() => {
          emit(oldHandle, { generation: 1, type: "data", data: enc.encode(`${ack}\nabc`) });
          setTimeout(() => {
            emit(oldHandle, { generation: 1, type: "data", data: enc.encode("def") });
          }, 2);
        });
        return { status: "ok" };
      },
      pauseLease: async () => {
        // Simulate in-flight `ghi` arriving on the old channel right as pause completes
        queueMicrotask(() => {
          emit(oldHandle, { generation: 1, type: "data", data: enc.encode("ghi") });
        });
        return { status: "ok", generation: 1, bufferedCount: 0 };
      },
      handoff: async (_h, { nextOwnerInstanceId, trailingBytes }) => {
        queuedForResume = trailingBytes && trailingBytes.byteLength > 0 ? [trailingBytes] : [];
        return {
          status: "ok",
          leaseHandle: newHandle,
          ownerInstanceId: nextOwnerInstanceId,
          generation: 2,
          displayLabel: "Mock Meter",
        };
      },
      resumeLease: async () => {
        for (const chunk of queuedForResume) {
          emit(newHandle, { generation: 2, type: "data", data: chunk });
        }
        queuedForResume = [];
        return { status: "ok", flushedCount: 1 };
      },
      close: async () => ({ status: "ok" }),
      subscribeLease: (handle, listener) => {
        let set = listeners.get(handle);
        if (!set) {
          set = new Set();
          listeners.set(handle, set);
        }
        set.add(listener);
        return () => set?.delete(listener);
      },
    };
    (window as unknown as { electronAPI?: { serial?: DesktopSerialIpcBridge } }).electronAPI = {
      serial: mockBridge,
    };

    const coordinator = new WorkshopSerialCoordinator();
    const probe = await coordinator.identifyHardwareOnDemand({ conflictWindowMs: 15 });
    expect(probe.status).toBe("identified");
    if (probe.status !== "identified") return;

    const newLease = await probe.handoffTo("registry:lab.meter@1.0.0#g1");
    const received: string[] = [];
    newLease.subscribe((ev) => {
      if (ev.type === "data") received.push(dec.decode(ev.data));
    });
    await new Promise((r) => setTimeout(r, 20));
    emit(newHandle, { generation: 2, type: "data", data: enc.encode("jkl") });
    await new Promise((r) => setTimeout(r, 10));

    expect(received.join("")).toBe("abcdefghijkl");
    await newLease.close();
  });

  // -------------------------------------------------------------------------
  // P0-01 + P1-05: Real WorkshopPanel live revocation abort + install-and-connect lifecycle
  // -------------------------------------------------------------------------
  it("P0-01: WorkshopPanel aborts handoff and disposes pre-activated instance when live catalog shows revocation", async () => {
    let onSerialLeaseCalls = 0;
    let disposeCalls = 0;
    let handoffCalls = 0;
    let releaseCalls = 0;

    await workshopV3Runtime.activate(
      {
        manifestVersion: 3,
        id: "lab.revoked",
        version: "1.0.0",
        entry: "index.js",
        nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
        requiredCapabilities: ["serial"],
        source: "registry",
      },
      {
        moduleLoader: async () => ({
          activate() {},
          onSerialLease() {
            onSerialLeaseCalls += 1;
          },
          dispose() {
            disposeCalls += 1;
          },
        }),
      },
    );

    vi.spyOn(workshopSerialCoordinator, "detectTransport").mockResolvedValue({ transport: "web-serial" });
    vi.spyOn(workshopSerialCoordinator, "identifyHardwareOnDemand").mockResolvedValue({
      status: "identified",
      identity: { deviceModel: "lab.box-v1", pluginIdHint: null },
      displayLabel: "Lab Box",
      handoffTo: async () => {
        handoffCalls += 1;
        throw new Error("should not be called");
      },
      release: async () => {
        releaseCalls += 1;
      },
    });

    // First GET /v3/catalog returns active (during identify); second GET /v3/catalog (live re-verify before handoff) shows revoked!
    let fetchCount = 0;
    globalThis.fetch = vi.fn(async () => {
      fetchCount += 1;
      const revokedNow = fetchCount >= 2;
      const body: V3CatalogResponseDto = {
        verified: true,
        last_verified_at: "2026-12-19T00:00:00Z",
        host_native_api: "1.0.0",
        host_lumina_version: "2.0.1",
        index: {
          schemaVersion: 3,
          sequence: revokedNow ? 11 : 10,
          modules: [
            {
              moduleId: "lab.revoked",
              publisher: "Lab",
              name: { "zh-CN": "Revoked Meter", "en-US": "Revoked Meter" },
              summary: { "zh-CN": "s", "en-US": "s" },
              versions: [
                {
                  version: "1.0.0",
                  sha256: "a".repeat(64),
                  manifestSha256: "b".repeat(64),
                  nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
                  luminaVersion: { min: "2.0.0" },
                  requiredCapabilities: ["serial"],
                  platforms: ["web"],
                  hardwareMatch: { device_models: ["lab.box-v1"] },
                  reviewScope: ["native-frontend", "hardware-match"],
                  state: revokedNow ? "blocked" : "active",
                  revocation: revokedNow ? { reasonCode: "malware", severity: "critical" } : null,
                },
              ],
            },
          ],
        },
        effective_revocations: revokedNow
          ? {
              "lab.revoked@1.0.0": {
                moduleId: "lab.revoked",
                version: "1.0.0",
                reasonCode: "malware",
                severity: "critical",
              },
            }
          : {},
        installed: {
          "lab.revoked": {
            module_id: "lab.revoked",
            version: "1.0.0",
            source: "registry",
            enabled: true,
            intact: true,
            package_sha256: "a".repeat(64),
            manifest_sha256: "b".repeat(64),
          },
        },
      };
      return new Response(JSON.stringify(body), { status: 200 });
    }) as unknown as typeof fetch;

    const mockApi = {
      listModules: vi.fn(async () => ({ modules: [] })),
      getCatalog: vi.fn(async () => ({ source: "cache", verified: true, modules: [] })),
      installRegistry: vi.fn(async () => ({})),
      activateModule: vi.fn(async () => ({})),
      setModuleEnabled: vi.fn(async () => ({})),
    };

    render(<WorkshopPanel api={mockApi as never} runtimeMode="browser-restricted" />);

    const identifyBtn = await screen.findByRole("button", { name: /连接 \/ 识别测色硬件|Connect \/ Identify Colorimeter/i });
    fireEvent.click(identifyBtn);

    const connectBtn = await screen.findByRole("button", { name: /^(直接连接|Connect)$/i });
    fireEvent.click(connectBtn);

    await waitFor(() => {
      expect(disposeCalls).toBe(1);
    });
    expect(handoffCalls).toBe(0);
    expect(onSerialLeaseCalls).toBe(0);
    expect(releaseCalls).toBeGreaterThanOrEqual(1);
    expect(workshopV3Runtime.getActiveInstance("lab.revoked")).toBeNull();
  });

  it("P1-05: WorkshopPanel Install & Connect completes install -> activate -> mount -> clears End Session -> dispose", async () => {
    let mountCalls = 0;
    let disposeCalls = 0;
    let releaseCalls = 0;

    vi.spyOn(workshopSerialCoordinator, "detectTransport").mockResolvedValue({ transport: "web-serial" });
    vi.spyOn(workshopSerialCoordinator, "identifyHardwareOnDemand").mockResolvedValue({
      status: "identified",
      identity: { deviceModel: "lab.new-v1", pluginIdHint: null },
      displayLabel: "New Meter",
      handoffTo: async () => {
        throw new Error("should release before install");
      },
      release: async () => {
        releaseCalls += 1;
      },
    });

    const activateSpy = vi.spyOn(workshopV3Runtime, "activate").mockImplementation(async (manifest) => {
      // Register a real mock instance through activate with custom moduleLoader
      activateSpy.mockRestore();
      return workshopV3Runtime.activate(manifest, {
        moduleLoader: async () => ({
          activate() {},
          mount(_slot, container) {
            mountCalls += 1;
            container.textContent = "V3 Mounted UI";
            return () => {
              container.textContent = "";
            };
          },
          dispose() {
            disposeCalls += 1;
          },
        }),
      });
    });

    let installedNow = false;
    globalThis.fetch = vi.fn(async () => {
      const body: V3CatalogResponseDto = {
        verified: true,
        last_verified_at: "2026-12-19T00:00:00Z",
        host_native_api: "1.0.0",
        host_lumina_version: "2.0.1",
        index: {
          schemaVersion: 3,
          sequence: 1,
          modules: [
            {
              moduleId: "lab.fresh",
              publisher: "Lab",
              name: { "zh-CN": "Fresh Meter", "en-US": "Fresh Meter" },
              summary: { "zh-CN": "s", "en-US": "s" },
              versions: [
                {
                  version: "1.0.0",
                  sha256: "a".repeat(64),
                  manifestSha256: "b".repeat(64),
                  nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
                  luminaVersion: { min: "2.0.0" },
                  requiredCapabilities: ["serial", "ui"],
                  platforms: ["web"],
                  hardwareMatch: { device_models: ["lab.new-v1"] },
                  reviewScope: ["native-frontend", "hardware-match"],
                  state: "active",
                  revocation: null,
                },
              ],
            },
          ],
        },
        installed: installedNow
          ? {
              "lab.fresh": {
                module_id: "lab.fresh",
                version: "1.0.0",
                source: "registry",
                enabled: true,
                intact: true,
                package_sha256: "a".repeat(64),
                manifest_sha256: "b".repeat(64),
              },
            }
          : {},
      };
      return new Response(JSON.stringify(body), { status: 200 });
    }) as unknown as typeof fetch;

    const mockApi = {
      listModules: vi.fn(async () => ({ modules: [] })),
      getCatalog: vi.fn(async () => ({ source: "cache", verified: true, modules: [] })),
      installRegistry: vi.fn(async () => {
        installedNow = true;
        return {};
      }),
      activateModule: vi.fn(async () => ({})),
      setModuleEnabled: vi.fn(async () => ({})),
    };

    render(<WorkshopPanel api={mockApi as never} runtimeMode="browser-restricted" />);

    const identifyBtn = await screen.findByRole("button", { name: /连接 \/ 识别测色硬件|Connect \/ Identify Colorimeter/i });
    fireEvent.click(identifyBtn);

    const installBtn = await screen.findByRole("button", { name: /安装并连接|Install & Connect/i });
    fireEvent.click(installBtn);

    await waitFor(() => {
      expect(mountCalls).toBe(1);
    });
    expect(releaseCalls).toBe(1);
    expect(mockApi.installRegistry).toHaveBeenCalledWith("lab.fresh", "1.0.0");
    expect(mockApi.activateModule).toHaveBeenCalledWith("lab.fresh", "1.0.0");
    // Stale "结束当前连接" button MUST be gone after install!
    expect(screen.queryByRole("button", { name: /结束当前连接|End Current Session/i })).toBeNull();
    expect(screen.getByText("V3 Mounted UI")).toBeTruthy();

    // Dispose plugin cleans up cleanly
    const disposeBtn = screen.getByRole("button", { name: /停用并释放插件|Dispose Plugin/i });
    fireEvent.click(disposeBtn);
    await waitFor(() => {
      expect(disposeCalls).toBe(1);
    });
    expect(workshopV3Runtime.getActiveInstance("lab.fresh")).toBeNull();
  });

  // -------------------------------------------------------------------------
  // P1-10: Pre-preview form guard, batch block, duplicate preserves original
  // -------------------------------------------------------------------------
  it("P1-10: blocks submitFullPipeline before preview on missing plugin, blocks batch with active form, and duplicate preserves original", async () => {
    const submitPreviewSpy = vi.fn(async () => {});
    useConverterStore.setState({
      sessionId: null,
      isLoading: false,
      isGenerating: false,
      error: null,
      workshopForm: {
        formId: "missing.plugin/fancy-stand",
        providerId: "missing-provider",
        providerVersion: "1.0.0",
        schemaVersion: 1,
        params: { tilt: 15 },
        managedAssetRefs: [],
      },
      submitPreview: submitPreviewSpy,
    });

    const fullRes = await useConverterStore.getState().submitFullPipeline();
    expect(fullRes).toBeNull();
    expect(submitPreviewSpy).toHaveBeenCalledTimes(0);
    expect(useConverterStore.getState().error).toBeTruthy();

    // Clicking "复制为基础平面项目" MUST NOT mutate original workshopForm to null!
    render(<ConverterWorkshopFormSection />);
    const dupBtn = screen.getByRole("button", { name: /复制为基础平面项目|Duplicate as Flat Project/i });
    fireEvent.click(dupBtn);

    expect(useConverterStore.getState().workshopForm?.formId).toBe("missing.plugin/fancy-stand");
    expect(screen.getByRole("button", { name: /打开新建的基础平面副本|Open Flat Copy/i })).toBeTruthy();

    // Batch mode with active builtin picture-frame MUST be blocked (0 batch API calls)
    const fakeFile = new File([new Uint8Array([1, 2, 3])], "a.png", { type: "image/png" });
    useConverterStore.setState({
      batchFiles: [fakeFile],
      batchLoading: false,
      error: null,
      lut_name: "test-lut",
      workshopForm: {
        formId: BUILTIN_FRAME_FORM_ID,
        providerId: BUILTIN_FRAME_PROVIDER_ID,
        providerVersion: "1.0.0",
        schemaVersion: 1,
        params: { borderWidthMm: 8, backplateThicknessMm: 1.6, hangingHoleDiameterMm: 4, frameSlotIndex: 1 },
        managedAssetRefs: [],
      },
    });
    const fetchSpy = vi.fn();
    globalThis.fetch = fetchSpy as unknown as typeof fetch;
    await useConverterStore.getState().submitBatch();
    expect(fetchSpy).toHaveBeenCalledTimes(0);
    expect(useConverterStore.getState().error).toContain("批量生成暂不支持工坊创作形态插件");
  });
});
