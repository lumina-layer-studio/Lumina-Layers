import { createRequire } from "node:module";
import { EventEmitter } from "node:events";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { WorkshopSerialCoordinator, workshopSerialCoordinator } from "../serial/serialBridge";
import { workshopV3Runtime } from "../v3/loader";
import { ensureWorkshopV3Bootstrapped } from "../v3/bootstrap";
import { BUILTIN_FRAME_FORM_ID, BUILTIN_FRAME_PROVIDER_ID } from "../v3/builtin/frameReferencePlugin";
import { ConverterWorkshopFormSection } from "../v3/ConverterWorkshopFormSection";
import { WorkshopPanel } from "../WorkshopPanel";
import { HardwareConnectBar, type V3CatalogResponseDto } from "../v3/HardwareConnectBar";
import { DEFAULT_STATE, useConverterStore } from "../../stores/converter";
import { useProjectSessionStore } from "../../stores/projectSessionStore";
import { useSettingsStore } from "../../stores/settingsStore";
import { activateForkedProjectCopy, reopenPreservedProject, saveCurrentProject, useProjectUi } from "../../project/controller";
import { createConverterProjectAdapter } from "../../project/adapters/converterAdapter";
import { createProjectSnapshot } from "../../project/identity";
import { parseProject, serializeProject } from "../../project/archive";
import { projectAdapterRegistry } from "../../project/adapters/registry";
import type { ProjectFileEntry, ProjectFileHandle } from "../../project/files";
import apiClient from "../../api/client";
import { ColorMode } from "../../api/types";
import {
  PROJECT_CONTAINER_VERSION,
  PROJECT_FORMAT,
  PROJECT_SCHEMA_VERSION,
  type ProjectSnapshot,
} from "../../project/types";

const nodeRequire = createRequire(import.meta.url);

function makeOriginalMissingFormSnapshot(projectId = "orig-r5-proj"): ProjectSnapshot {
  const now = "2026-12-19T00:00:00Z";
  return {
    manifest: {
      format: PROJECT_FORMAT,
      containerVersion: PROJECT_CONTAINER_VERSION,
      schemaVersion: PROJECT_SCHEMA_VERSION,
      projectId,
      revisionId: `${projectId}-rev-1`,
      name: "Original Missing-Form Project",
      workflowKinds: ["converter"],
      createdAt: now,
      modifiedAt: now,
      entryDocumentId: "converter",
      documents: [
        {
          documentId: "converter",
          kind: "converter",
          schemaVersion: 1,
          path: "documents/converter.json",
        },
      ],
      resources: [],
      thumbnail: null,
      requiredCapabilities: [],
      degradedFields: [],
      warnings: [],
    },
    project: {
      projectId,
      revisionId: `${projectId}-rev-1`,
      name: "Original Missing-Form Project",
      workflowKinds: ["converter"],
      entryDocumentId: "converter",
      sourceProjectId: null,
      sourceRevisionId: null,
      documentIds: ["converter"],
      resourceRefs: [],
    },
    documents: {
      converter: {
        documentId: "converter",
        kind: "converter",
        schemaVersion: 1,
        payload: {
          workshopForm: {
            formId: "thirdparty.missing-frame",
            providerId: "thirdparty.missing",
            providerVersion: "1.0.0",
            schemaVersion: 1,
            params: { borderWidthMm: 9 },
            managedAssetRefs: [],
          },
        },
        inputRevisionIds: [],
        resourceRefs: [],
        requiredCapabilities: [],
      },
    },
    assets: {},
    thumbnail: null,
  };
}

describe("Workshop v3 R5 Regressions (P0-02 / P1-04 / P1-05 / P1-11)", () => {
  const origFetch = globalThis.fetch;
  const origSerial = (navigator as unknown as { serial?: unknown }).serial;
  const origElectronApi = (window as unknown as { electronAPI?: unknown }).electronAPI;
  const origAxiosAdapter = apiClient.defaults.adapter;
  const origSavePicker = (window as unknown as { showSaveFilePicker?: unknown }).showSaveFilePicker;

  beforeEach(() => {
    ensureWorkshopV3Bootstrapped();
    Object.defineProperty(window, "isSecureContext", { value: true, configurable: true });
    useSettingsStore.setState({ language: "zh" });
    useConverterStore.setState({
      ...DEFAULT_STATE,
      workshopForm: null,
      sessionId: null,
      modelUrl: null,
      previewGlbUrl: null,
      downloadUrl: null,
      threemfDiskPath: null,
      target_width_mm: 40,
      aspectRatio: 40 / 24,
      lut_name: "RYBW_Test",
      lutList: ["RYBW_Test"],
      lutListFull: [{ name: "RYBW_Test", color_mode: ColorMode.FOUR_COLOR_RYBW, path: "RYBW_Test.npz" }],
      color_mode: ColorMode.FOUR_COLOR_RYBW,
      source_version: "legacy",
    });
    useProjectSessionStore.getState().reset();
    useProjectUi.setState({
      name: "Untitled",
      entry: null,
      draftId: "draft-r5",
      limited: [],
      notice: null,
      recoveryError: null,
      centerOpen: false,
    });
  });

  afterEach(async () => {
    cleanup();
    globalThis.fetch = origFetch;
    apiClient.defaults.adapter = origAxiosAdapter;
    if (origSerial === undefined) {
      delete (navigator as unknown as { serial?: unknown }).serial;
    } else {
      Object.defineProperty(navigator, "serial", { value: origSerial, configurable: true });
    }
    if (origElectronApi === undefined) {
      delete (window as unknown as { electronAPI?: unknown }).electronAPI;
    } else {
      (window as unknown as { electronAPI?: unknown }).electronAPI = origElectronApi;
    }
    if (origSavePicker === undefined) {
      delete (window as unknown as { showSaveFilePicker?: unknown }).showSaveFilePicker;
    } else {
      (window as unknown as { showSaveFilePicker?: unknown }).showSaveFilePicker = origSavePicker;
    }
    for (const inst of workshopV3Runtime.listActiveInstances()) {
      if (inst.manifest.id !== "builtin.picture-frame") {
        await workshopV3Runtime.dispose(inst.manifest.id).catch(() => {});
      }
    }
    vi.restoreAllMocks();
  });

  // -------------------------------------------------------------------------
  // P0-02: Flat copy detaches original file handle (0 writes to original)
  //        and Reopen Preserved Original Project restores full workflow state
  // -------------------------------------------------------------------------
  it("P0-02: flat copy detaches original file handle on saveCurrentProject and reopening restores 40mm + form + dirty + entry", async () => {
    const converterAdapter = createConverterProjectAdapter();
    if (!projectAdapterRegistry.get("converter")) {
      projectAdapterRegistry.register(converterAdapter);
    }
    apiClient.defaults.adapter = vi.fn(async (config) => {
      if (String(config.url ?? "").includes("/lut/project-source")) {
        return {
          data: new Blob([new Uint8Array([1, 2, 3, 4])]),
          status: 200,
          statusText: "OK",
          headers: { "x-project-filename": "RYBW_Test.npz" },
          config,
        };
      }
      return { data: {}, status: 200, statusText: "OK", headers: {}, config };
    });

    const writeSpy = vi.fn(async () => {});
    const closeSpy = vi.fn(async () => {});
    const abortSpy = vi.fn(async () => {});
    const originalHandle: ProjectFileHandle = {
      name: "original.lum",
      requestPermission: vi.fn(async () => "granted" as const),
      createWritable: vi.fn(async () => ({
        write: writeSpy,
        close: closeSpy,
        abort: abortSpy,
      })),
      getFile: vi.fn(async () => new File([], "original.lum")),
      isSameEntry: vi.fn(async (other) => other === originalHandle),
    };
    const originalEntry: ProjectFileEntry = {
      fileEntryId: "original-entry",
      projectId: "orig-r5-proj",
      revisionId: "orig-r5-proj-rev-1",
      name: "Original Missing-Form Project",
      workflowKinds: ["converter"],
      modifiedAt: "2026-12-19T00:00:00Z",
      lastOpenedAt: "2026-12-19T00:00:00Z",
      pinned: false,
      handle: originalHandle,
    };

    // Mock save file picker for the detached flat copy so saveCurrentProject cancels or writes to a NEW handle
    const flatCopyWriteSpy = vi.fn(async () => {});
    const flatCopyCloseSpy = vi.fn(async () => {});
    const flatCopyHandle: ProjectFileHandle = {
      name: "flat-copy.lum",
      requestPermission: vi.fn(async () => "granted" as const),
      createWritable: vi.fn(async () => ({
        write: flatCopyWriteSpy,
        close: flatCopyCloseSpy,
        abort: vi.fn(async () => {}),
      })),
      getFile: vi.fn(async () => new File([], "flat-copy.lum")),
      isSameEntry: vi.fn(async (other) => other === flatCopyHandle),
    };
    (window as unknown as { showSaveFilePicker?: unknown }).showSaveFilePicker = vi.fn(
      async () => flatCopyHandle,
    );

    const origSnapshot = makeOriginalMissingFormSnapshot("orig-r5-proj");
    useProjectSessionStore.getState().activate(origSnapshot, {
      savedRevisionId: null,
      dirty: true,
    });
    const origWorkId = "11111111-2222-4333-8444-555555555555";
    useProjectUi.setState({
      name: origSnapshot.manifest.name,
      entry: originalEntry,
      draftId: origSnapshot.project.projectId,
      activeWorkId: origWorkId,
    });
    useConverterStore.setState({
      target_width_mm: 40,
      workshopForm: {
        formId: "thirdparty.missing-frame",
        providerId: "thirdparty.missing",
        providerVersion: "1.0.0",
        schemaVersion: 1,
        params: { borderWidthMm: 9 },
        managedAssetRefs: [],
      },
    });

    const epochBefore = useProjectSessionStore.getState().runtimeEpoch;
    render(<ConverterWorkshopFormSection />);

    // 1. Click duplicate -> original form & entry still intact
    fireEvent.click(screen.getByRole("button", { name: "复制为基础平面项目" }));
    expect(useConverterStore.getState().workshopForm?.formId).toBe("thirdparty.missing-frame");
    expect(useProjectUi.getState().entry).toBe(originalEntry);
    expect(useProjectUi.getState().activeWorkId).toBe(origWorkId);

    // 2. Click open flat copy -> detached from original handle, independent name, epoch incremented
    fireEvent.click(screen.getByRole("button", { name: "打开新建的基础平面副本" }));
    expect(useProjectSessionStore.getState().activeProjectId).toMatch(/^flat-copy-/);
    expect(useProjectSessionStore.getState().runtimeEpoch).toBe(epochBefore + 1);
    expect(useProjectUi.getState().entry).toBeNull();
    expect(useProjectUi.getState().activeWorkId).toBeNull();
    expect(useProjectUi.getState().name).toContain("基础平面副本");
    expect(useConverterStore.getState().workshopForm).toBeNull();

    // 3. Normal saveCurrentProject() MUST NOT write to originalHandle!
    await saveCurrentProject(false);
    expect(writeSpy).toHaveBeenCalledTimes(0);
    expect(closeSpy).toHaveBeenCalledTimes(0);
    expect(flatCopyWriteSpy).toHaveBeenCalledTimes(1);

    // 4. Edit flat copy width to 88mm, then click production "重新打开保留的原项目" button
    useConverterStore.setState({ target_width_mm: 88 });
    expect(useConverterStore.getState().target_width_mm).toBe(88);

    const reopenBtn = screen.getByRole("button", { name: "重新打开保留的原项目" });
    fireEvent.click(reopenBtn);

    // 5. Original workflow state, width=40mm, form, dirty=true, and originalEntry MUST all be restored!
    expect(useProjectSessionStore.getState().activeProjectId).toBe("orig-r5-proj");
    expect(useProjectSessionStore.getState().dirty).toBe(true);
    expect(useConverterStore.getState().target_width_mm).toBe(40);
    expect(useConverterStore.getState().workshopForm?.formId).toBe("thirdparty.missing-frame");
    expect(useProjectUi.getState().entry).toBe(originalEntry);
    expect(useProjectUi.getState().activeWorkId).toBe(origWorkId);

    const recaptured = await converterAdapter.capture();
    const recapturedPayload = recaptured.document.payload as Record<string, unknown>;
    expect((recapturedPayload.recipe as { base: { target_width_mm: number } }).base.target_width_mm).toBe(40);
    expect((recapturedPayload.workshopForm as { formId: string } | undefined)?.formId).toBe(
      "thirdparty.missing-frame",
    );
  });

  // -------------------------------------------------------------------------
  // P1-04: Unfinished second protocol frame exceeding wait limit (>200ms)
  //        MUST abort as conflicting_response and close port (0 leaked bytes)
  // -------------------------------------------------------------------------
  it("P1-04: rejects unfinished partial second protocol frame (>200ms) as conflicting_response and closes port", async () => {
    const enc = new TextEncoder();
    let closeCalls = 0;

    const fakePort = {
      readable: null as ReadableStream<Uint8Array> | null,
      writable: null as WritableStream<Uint8Array> | null,
      async open() {
        let ctrl: ReadableStreamDefaultController<Uint8Array> | null = null;
        this.readable = new ReadableStream<Uint8Array>({
          start(c) {
            ctrl = c;
          },
        });
        this.writable = new WritableStream<Uint8Array>({
          write(chunk) {
            const req = JSON.parse(new TextDecoder().decode(chunk).trim()) as { challenge: string };
            const firstAck = `${JSON.stringify({
              protocol: "lumina.hardware.hello",
              version: 1,
              type: "hello_ack",
              challenge: req.challenge,
              device_model: "lab.model-one",
            })}\n`;
            const secondAck = `${JSON.stringify({
              protocol: "lumina.hardware.hello",
              version: 1,
              type: "hello_ack",
              challenge: req.challenge,
              device_model: "lab.model-two",
            })}\n`;
            ctrl?.enqueue(enc.encode(firstAck));
            // 4ms later: send first 90 bytes of second conflicting ACK
            setTimeout(() => {
              try {
                ctrl?.enqueue(enc.encode(secondAck.slice(0, 90)));
              } catch {
                // Stream already closed by fail-closed abort
              }
            }, 4);
            // 260ms later (> 200ms partialFrameMaxWaitMs, < 3000ms probe timeout): send remainder
            setTimeout(() => {
              try {
                ctrl?.enqueue(enc.encode(secondAck.slice(90)));
              } catch {
                // Stream already closed by fail-closed abort
              }
            }, 260);
          },
        });
      },
      async close() {
        closeCalls += 1;
      },
    };

    Object.defineProperty(navigator, "serial", {
      value: { requestPort: vi.fn(async () => fakePort) },
      configurable: true,
    });

    const coordinator = new WorkshopSerialCoordinator();
    const outcome = await coordinator.identifyHardwareOnDemand({
      conflictWindowMs: 25,
      partialFrameMaxWaitMs: 120,
      timeoutMs: 3000,
    });

    expect(outcome.status).toBe("unidentified");
    if (outcome.status === "unidentified") {
      expect(outcome.reason).toBe("conflicting_response");
    }
    expect(closeCalls).toBe(1);
  });

  // -------------------------------------------------------------------------
  // P1-05: WorkshopPanel wired to REAL native-serial-bridge + REAL production
  //        createNativeSerialPortPicker distinguishes no_ports, all_ports_busy,
  //        cancelled, and selected
  // -------------------------------------------------------------------------
  it("P1-05: WorkshopPanel with real native-serial-bridge & production port picker distinguishes no_ports, all_ports_busy, cancelled, and selected", async () => {
    const {
      createNativeSerialBridge,
      createHostSerialOwnerAuthorizer,
      createNativeSerialPortPicker,
    } = nodeRequire("../../../../electron/native-serial-bridge.cjs");

    class FakeWorkerChild extends EventEmitter {
      postMessage(msg: { requestId: string; command: string }) {
        if (msg.command === "probe") {
          queueMicrotask(() =>
            this.emit("message", {
              requestId: msg.requestId,
              command: "probe",
              ok: true,
              value: { available: true },
            }),
          );
        } else if (msg.command === "list") {
          queueMicrotask(() =>
            this.emit("message", {
              requestId: msg.requestId,
              command: "list",
              ok: true,
              value: currentPorts,
            }),
          );
        } else if (msg.command === "open") {
          queueMicrotask(() =>
            this.emit("message", { requestId: msg.requestId, command: "open", ok: true }),
          );
        } else if (msg.command === "close") {
          queueMicrotask(() =>
            this.emit("message", { requestId: msg.requestId, command: "close", ok: true }),
          );
        }
      }
      kill() {
        queueMicrotask(() => this.emit("exit", 0));
      }
    }

    let currentPorts: Array<{ path: string; manufacturer: string }> = [];
    let dialogCalls = 0;
    let dialogResponse = 0;

    const fakeSender = Object.assign(new EventEmitter(), {
      id: 77,
      send: vi.fn(),
      isDestroyed: () => false,
    });
    const fakeEvent = {
      sender: fakeSender,
      senderFrame: { url: "http://127.0.0.1:4174/" },
    };

    const authorizer = createHostSerialOwnerAuthorizer({
      probeOwnerId: "host.hardware-probe",
      issueHostOwnerId: true,
      verifyPluginOwner: async () => ({ ok: true, grantedCapabilities: ["serial"] }),
    });
    const picker = createNativeSerialPortPicker({
      getLang: () => "zh",
      showMessageBox: async () => {
        dialogCalls += 1;
        return { response: dialogResponse };
      },
    });
    const bridge = createNativeSerialBridge({
      isTrustedIpcSender: () => true,
      authorizeOwner: authorizer.authorizeOwner,
      pickPort: picker,
      spawnWorker: () => {
        const child = new FakeWorkerChild();
        queueMicrotask(() => child.emit("message", { type: "ready" }));
        return child;
      },
    });

    (window as unknown as { electronAPI?: unknown }).electronAPI = {
      serial: {
        status: () => bridge.getStatus(fakeEvent),
        registerPluginOwner: (payload: { moduleId: string; version: string }) =>
          authorizer.registerOwner({
            moduleId: payload.moduleId,
            version: payload.version,
            webContentsId: fakeSender.id,
          }),
        revokePluginOwner: async (ownerId: string) => {
          authorizer.revokeOwner(ownerId, { webContentsId: fakeSender.id });
          await bridge.releaseOwnerByHost(ownerId, "owner_revoked");
          return { ok: true };
        },
        requestProbeLease: () =>
          bridge.requestLease(fakeEvent, { ownerInstanceId: "host.hardware-probe" }),
        requestPluginLease: (ownerInstanceId: string) =>
          bridge.requestLease(fakeEvent, { ownerInstanceId }),
        open: (handle: string, opts: { baudRate?: number }) =>
          bridge.openLease(fakeEvent, handle, opts),
        write: (handle: string, bytes: Uint8Array) =>
          bridge.writeLease(fakeEvent, handle, bytes),
        pauseLease: (handle: string) => bridge.pauseLease(fakeEvent, handle),
        handoff: (handle: string, opts: { nextOwnerInstanceId: string; trailingBytes?: Uint8Array }) =>
          bridge.handoffLease(fakeEvent, handle, opts),
        resumeLease: (handle: string) => bridge.resumeLease(fakeEvent, handle),
        close: (handle: string) => bridge.closeLease(fakeEvent, handle),
        releaseProbeLeases: () => bridge.releaseOwnerByHost("host.hardware-probe", "probe_released"),
        subscribeLease: () => () => {},
      },
    };

    const catalogBody: V3CatalogResponseDto = {
      verified: true,
      last_verified_at: "2026-12-19T00:00:00Z",
      host_native_api: "1.0.0",
      host_lumina_version: "2.0.1",
      effective_revocations: {},
      index: {
        schemaVersion: 3,
        sequence: 1,
        modules: [
          {
            moduleId: "lab.meter",
            publisher: "Lab",
            name: { "zh-CN": "实验室测色仪", "en-US": "Lab Meter" },
            summary: { "zh-CN": "测试", "en-US": "Test" },
            versions: [
              {
                version: "1.0.0",
                state: "active",
                sha256: "a".repeat(64),
                manifestSha256: "b".repeat(64),
                platforms: ["darwin", "win32", "linux", "web"],
                luminaVersion: { min: "2.0.0" },
                nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
                reviewScope: ["native-frontend", "hardware-match"],
                requiredCapabilities: ["ui", "serial"],
                hardwareMatch: { device_models: ["lab.box-v1"] },
                revocation: null,
              },
            ],
          },
        ],
      },
      installed: {
        "lab.meter": {
          module_id: "lab.meter",
          version: "1.0.0",
          source: "registry",
          enabled: true,
          intact: true,
          package_sha256: "a".repeat(64),
          manifest_sha256: "b".repeat(64),
        },
      },
    };

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/workshop/v1/v3/catalog")) {
        return new Response(
          JSON.stringify({
            ...catalogBody,
            installed: installedNow ? catalogBody.installed : {},
          }),
          { status: 200 },
        );
      }
      if (url.includes("/api/workshop/v1/catalog")) {
        return new Response(JSON.stringify({ source: "cache", modules: [] }), { status: 200 });
      }
      if (url.includes("/api/workshop/v1/modules")) {
        return new Response(JSON.stringify({ modules: [] }), { status: 200 });
      }
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    }) as typeof fetch;

    let installedNow = false;
    const mockApi = {
      listModules: vi.fn(async () => ({ modules: [] })),
      getCatalog: vi.fn(async () => ({ source: "cache", modules: [] })),
      installRegistry: vi.fn(async () => {
        installedNow = true;
        return {};
      }),
      activateModule: vi.fn(async () => ({})),
      setModuleEnabled: vi.fn(async () => ({})),
    };

    vi.spyOn(workshopSerialCoordinator, "identifyHardwareOnDemand").mockResolvedValue({
      status: "identified",
      identity: { deviceModel: "lab.box-v1", pluginIdHint: null },
      displayLabel: "Lab Box",
      handoffTo: async () => {
        throw new Error("not used in direct connect test");
      },
      release: async () => {},
    });

    const receivedLeases: unknown[] = [];
    const realActivate = workshopV3Runtime.activate.bind(workshopV3Runtime);
    vi.spyOn(workshopV3Runtime, "activate").mockImplementation((manifest) =>
      realActivate(manifest, {
        moduleLoader: async () => ({
          activate() {},
          onSerialLease(lease: unknown) {
            receivedLeases.push(lease);
          },
          dispose() {},
        }),
      }),
    );

    render(<WorkshopPanel api={mockApi as never} runtimeMode="desktop-secure" />);

    const identifyBtn = await screen.findByRole("button", { name: /连接 \/ 识别测色硬件/ });
    await waitFor(() => expect(identifyBtn).not.toBeDisabled());
    fireEvent.click(identifyBtn);

    const connectBtn = await screen.findByRole("button", { name: /^直接连接$|安装并连接/ });
    fireEvent.click(connectBtn);
    await waitFor(() =>
      expect(screen.getByRole("status").textContent).toContain("已安装并激活"),
    );

    const directBtn = await screen.findByRole("button", { name: /已知插件，直接连接/ });

    // 1. No ports -> no dialog, status shows serial_no_ports (NOT cancelled!)
    currentPorts = [];
    fireEvent.click(directBtn);
    await waitFor(() =>
      expect(screen.getByRole("status").textContent).toContain("serial_no_ports"),
    );
    expect(screen.getByRole("status").textContent).not.toContain("已取消串口选择");
    expect(dialogCalls).toBe(0);

    // 2. Single port available, user cancels -> dialog called once, status shows cancelled
    currentPorts = [{ path: "/dev/ttyUSB77", manufacturer: "Lab" }];
    dialogResponse = 1; // Cancel
    fireEvent.click(directBtn);
    await waitFor(() =>
      expect(screen.getByRole("status").textContent).toContain("已取消串口选择"),
    );
    expect(dialogCalls).toBe(1);

    // 3. Single port available, user selects it -> connected!
    dialogResponse = 0; // Select port 0
    fireEvent.click(directBtn);
    await waitFor(() => expect(receivedLeases.length).toBe(1));
    expect(dialogCalls).toBe(2);

    // 4. Same single port is now busy -> clicking direct connect again reports serial_all_ports_busy (NOT cancelled, NO dialog!)
    fireEvent.click(directBtn);
    await waitFor(() =>
      expect(screen.getByRole("status").textContent).toContain("serial_all_ports_busy"),
    );
    expect(screen.getByRole("status").textContent).not.toContain("已取消串口选择");
    expect(dialogCalls).toBe(2);

    await bridge.dispose();
  });

  // -------------------------------------------------------------------------
  // P1-11: Restored project auto-preview MUST attach async workshop_form_plan
  //        (same FormData pipeline as manual preview, for both PNG and SVG)
  // -------------------------------------------------------------------------
  it("P1-11: converterAdapter restore auto-preview attaches workshop_form_plan for builtin picture-frame (PNG & SVG)", async () => {
    const converterAdapter = createConverterProjectAdapter();
    for (const sample of [
      {
        name: "red.png",
        type: "image/png",
        bytes: new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10, 0, 0, 0, 0]),
      },
      {
        name: "art.svg",
        type: "image/svg+xml",
        bytes: new TextEncoder().encode(
          '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="48"><rect width="80" height="48" fill="rgba(255,0,0,0.5)"/></svg>',
        ),
      },
    ]) {
      apiClient.defaults.adapter = vi.fn(async (config) => {
        if (String(config.url ?? "").includes("/lut/project-source")) {
          return {
            data: new Blob([new Uint8Array([1, 2, 3, 4])]),
            status: 200,
            statusText: "OK",
            headers: { "x-project-filename": "RYBW_Test.npz" },
            config,
          };
        }
        return { data: {}, status: 200, statusText: "OK", headers: {}, config };
      });
      const file = new File([sample.bytes], sample.name, { type: sample.type });
      useConverterStore.setState({
        ...DEFAULT_STATE,
        imageFile: file,
        sessionId: "prev-session-id",
        target_width_mm: 40,
        target_height_mm: 24,
        aspectRatio: 40 / 24,
        lut_name: "RYBW_Test",
        lutList: ["RYBW_Test"],
        lutListFull: [{ name: "RYBW_Test", color_mode: ColorMode.FOUR_COLOR_RYBW, path: "RYBW_Test.npz" }],
        color_mode: ColorMode.FOUR_COLOR_RYBW,
        source_version: "legacy",
        workshopForm: {
          formId: BUILTIN_FRAME_FORM_ID,
          providerId: BUILTIN_FRAME_PROVIDER_ID,
          providerVersion: "1.0.0",
          schemaVersion: 1,
          params: {
            borderWidthMm: 8,
            backplateThicknessMm: 1.6,
            hangingHoleDiameterMm: 4,
            frameSlotIndex: 0,
          },
          managedAssetRefs: [],
        },
      });

      const captured = await converterAdapter.capture();
      const snapshot = createProjectSnapshot({
        name: `Frame Project (${sample.name})`,
        workflowKinds: ["converter"],
        documents: [captured.document],
        assets: captured.assets,
      });
      const bytes = await serializeProject(snapshot);
      const parsed = await parseProject(bytes);

      let capturedFormData: FormData | null = null;
      apiClient.defaults.adapter = vi.fn(async (config) => {
        const url = String(config.url ?? "");
        if (url.includes("/convert/preview")) {
          capturedFormData = config.data as FormData;
          return {
            data: {
              session_id: "restored-session-1",
              status: "ok",
              message: "ok",
              preview_url: "/api/files/preview.png",
              preview_glb_url: "/api/files/preview.glb",
              palette: [],
              dimensions: { width: 56, height: 40 },
            },
            status: 200,
            statusText: "OK",
            headers: {},
            config,
          };
        }
        if (url.includes("/selection")) {
          return {
            data: {
              session_id: "restored-session-1",
              editor_content_revision: 1,
              selection_revision: 1,
              components: [],
              selected_color_hexes: [],
            },
            status: 200,
            statusText: "OK",
            headers: {},
            config,
          };
        }
        return { data: {}, status: 200, statusText: "OK", headers: {}, config };
      });

      const prepared = (await converterAdapter.prepareRestore(parsed, {
        projectId: parsed.project.projectId,
        revisionId: parsed.project.revisionId,
        runtimeEpoch: 1,
        isCurrent: () => true,
      })) as { state?: { workshopForm?: { formId?: string } | null } };
      expect(prepared.state?.workshopForm?.formId).toBe(BUILTIN_FRAME_FORM_ID);
      expect(capturedFormData).toBeInstanceOf(FormData);
      expect(capturedFormData!.get("target_width_mm")).toBe("40");

      const rawPlan = capturedFormData!.get("workshop_form_plan");
      expect(typeof rawPlan).toBe("string");
      const plan = JSON.parse(String(rawPlan)) as {
        formId: string;
        parts: Array<{ partId: string }>;
        boundingBoxMm: { width: number; height: number; depth: number };
      };
      expect(plan.formId).toBe(BUILTIN_FRAME_FORM_ID);
      expect(Array.isArray(plan.parts)).toBe(true);
      expect(plan.parts.length).toBeGreaterThan(0);
      expect(plan.boundingBoxMm.width).toBeCloseTo(56, 3);
      expect(plan.boundingBoxMm.height).toBeCloseTo(40, 3);
      expect(plan.boundingBoxMm.depth).toBeCloseTo(2.8, 3);
    }
  });

  it("R6 P0-02: blocks flat-copy/reopen switching while saveCurrentProject awaits requestPermission and aborts with 0 writes if ownership changes", async () => {
    const converterAdapter = createConverterProjectAdapter();
    if (!projectAdapterRegistry.get("converter")) {
      projectAdapterRegistry.register(converterAdapter);
    }
    apiClient.defaults.adapter = vi.fn(async (config) => {
      if (String(config.url ?? "").includes("/lut/project-source")) {
        return {
          data: new Blob([new Uint8Array([1, 2, 3, 4])]),
          status: 200,
          statusText: "OK",
          headers: { "x-project-filename": "RYBW_Test.npz" },
          config,
        };
      }
      return { data: {}, status: 200, statusText: "OK", headers: {}, config };
    });

    const writtenChunks: Uint8Array[] = [];
    const writeSpy = vi.fn(async (chunk: unknown) => {
      if (chunk instanceof Uint8Array) writtenChunks.push(chunk);
      else if (chunk instanceof Blob) writtenChunks.push(new Uint8Array(await chunk.arrayBuffer()));
    });
    const closeSpy = vi.fn(async () => {});
    let resolvePermission!: (value: "granted" | "denied") => void;
    const permissionPromise = new Promise<"granted" | "denied">((resolve) => {
      resolvePermission = resolve;
    });

    const originalHandle: ProjectFileHandle = {
      name: "original.lum",
      requestPermission: vi.fn(() => permissionPromise),
      createWritable: vi.fn(async () => ({
        write: writeSpy,
        close: closeSpy,
        abort: vi.fn(async () => {}),
      })),
      getFile: vi.fn(async () => new File([], "original.lum")),
      isSameEntry: vi.fn(async (other) => other === originalHandle),
    };
    const originalEntry: ProjectFileEntry = {
      fileEntryId: "orig-r6-entry",
      projectId: "orig-r6-proj",
      revisionId: "orig-r6-proj-rev-1",
      name: "Original Missing-Form Project",
      workflowKinds: ["converter"],
      modifiedAt: "2026-12-19T00:00:00Z",
      lastOpenedAt: "2026-12-19T00:00:00Z",
      pinned: false,
      handle: originalHandle,
    };

    const origSnapshot = makeOriginalMissingFormSnapshot("orig-r6-proj");
    useProjectSessionStore.getState().activate(origSnapshot, {
      savedRevisionId: null,
      dirty: true,
    });
    const origWorkId = "11111111-2222-4333-8444-555555555555";
    useProjectUi.setState({
      name: origSnapshot.manifest.name,
      entry: originalEntry,
      draftId: origSnapshot.project.projectId,
      activeWorkId: origWorkId,
    });
    useConverterStore.setState({
      target_width_mm: 40,
      workshopForm: {
        formId: "thirdparty.missing-frame",
        providerId: "thirdparty.missing",
        providerVersion: "1.0.0",
        schemaVersion: 1,
        params: { borderWidthMm: 9 },
        managedAssetRefs: [],
      },
    });

    render(<ConverterWorkshopFormSection />);

    // 1. Click "Duplicate as Flat Project" so the "Open Flat Copy" button appears
    fireEvent.click(screen.getByRole("button", { name: "复制为基础平面项目" }));
    const openCopyBtn = screen.getByRole("button", { name: "打开新建的基础平面副本" }) as HTMLButtonElement;
    expect(openCopyBtn.disabled).toBe(false);

    // 2. Start saveCurrentProject() and pause inside requestPermission
    const savePromise = saveCurrentProject(false);
    await waitFor(() => {
      expect(useProjectSessionStore.getState().status).toBe("saving");
      expect(originalHandle.requestPermission).toHaveBeenCalledTimes(1);
    });

    // 3. During saving, UI button is disabled and controller mutex rejects both switch paths
    expect(openCopyBtn.disabled).toBe(true);
    fireEvent.click(openCopyBtn);
    expect(useProjectSessionStore.getState().activeProjectId).toBe("orig-r6-proj");
    expect(useProjectUi.getState().entry).toBe(originalEntry);
    expect(useProjectUi.getState().activeWorkId).toBe(origWorkId);

    const forkedSnap = makeOriginalMissingFormSnapshot("flat-copy-forced");
    expect(activateForkedProjectCopy(forkedSnap)).toBe(false);
    expect(reopenPreservedProject("orig-r6-proj")).toBeNull();
    expect(useProjectSessionStore.getState().activeProjectId).toBe("orig-r6-proj");

    // 4. Even if ownership is forcibly altered out-of-band before requestPermission resolves,
    //    saveCurrentProject MUST abort with 0 writes to originalHandle and NOT rebind originalEntry!
    useProjectSessionStore.getState().activate(forkedSnap, { savedRevisionId: null, dirty: true });
    useProjectUi.setState({ entry: null, draftId: forkedSnap.project.projectId, name: "Forced Flat Copy" });
    useConverterStore.setState({ workshopForm: null });

    resolvePermission("granted");
    const saved = await savePromise;
    expect(saved).toBe(false);
    expect(writeSpy).toHaveBeenCalledTimes(0);
    expect(closeSpy).toHaveBeenCalledTimes(0);
    expect(writtenChunks).toHaveLength(0);
    expect(useProjectUi.getState().entry).toBeNull();
    expect(useProjectSessionStore.getState().activeProjectId).toBe("flat-copy-forced");
  });

  it("R6 P1-02: HardwareConnectBar releases probe lease on failed handoffTo and succeeds on immediate retry without serial_all_ports_busy", async () => {
    const {
      createNativeSerialBridge,
      createHostSerialOwnerAuthorizer,
      createNativeSerialPortPicker,
      leaseEventChannel,
    } = nodeRequire("../../../../electron/native-serial-bridge.cjs");

    const leaseListeners = new Map<string, Set<(payload: unknown) => void>>();
    const fakeSender = Object.assign(new EventEmitter(), {
      id: 88,
      send: (channel: string, payload: unknown) => {
        const set = leaseListeners.get(channel);
        if (set) {
          for (const listener of set) listener(payload);
        }
      },
      isDestroyed: () => false,
    });
    const fakeEvent = {
      sender: fakeSender,
      senderFrame: { url: "http://127.0.0.1:4174/" },
    };

    class HelloFakeWorkerChild extends EventEmitter {
      postMessage(msg: { requestId?: string; command?: string; bytes?: Uint8Array }) {
        if (msg.command === "probe") {
          queueMicrotask(() =>
            this.emit("message", {
              requestId: msg.requestId,
              command: "probe",
              ok: true,
              value: { available: true },
            }),
          );
        } else if (msg.command === "list") {
          queueMicrotask(() =>
            this.emit("message", {
              requestId: msg.requestId,
              command: "list",
              ok: true,
              value: [{ path: "/dev/ttyUSB99", manufacturer: "Lab" }],
            }),
          );
        } else if (msg.command === "open") {
          queueMicrotask(() =>
            this.emit("message", { requestId: msg.requestId, command: "open", ok: true }),
          );
        } else if (msg.command === "write") {
          const text = msg.bytes ? new TextDecoder().decode(msg.bytes).trim() : "";
          queueMicrotask(() => {
            this.emit("message", { requestId: msg.requestId, command: "write", ok: true });
            try {
              const req = JSON.parse(text) as { type?: string; challenge?: string };
              if (req.type === "hello" && typeof req.challenge === "string") {
                const ack = `${JSON.stringify({
                  protocol: "lumina.hardware.hello",
                  version: 1,
                  type: "hello_ack",
                  challenge: req.challenge,
                  device_model: "lab.box-v1",
                })}\n`;
                this.emit("message", {
                  type: "data",
                  data: new TextEncoder().encode(ack),
                });
              }
            } catch {
              // ignore non-JSON writes
            }
          });
        } else if (msg.command === "close") {
          queueMicrotask(() =>
            this.emit("message", { requestId: msg.requestId, command: "close", ok: true }),
          );
        }
      }
      kill() {
        queueMicrotask(() => this.emit("exit", 0));
      }
    }

    const authorizer = createHostSerialOwnerAuthorizer({
      probeOwnerId: "host.hardware-probe",
      issueHostOwnerId: true,
      verifyPluginOwner: async () => ({ ok: true, grantedCapabilities: ["serial"] }),
    });
    const picker = createNativeSerialPortPicker({
      getLang: () => "zh",
      showMessageBox: async () => ({ response: 0 }),
    });
    const bridge = createNativeSerialBridge({
      isTrustedIpcSender: () => true,
      authorizeOwner: authorizer.authorizeOwner,
      pickPort: picker,
      spawnWorker: () => {
        const child = new HelloFakeWorkerChild();
        queueMicrotask(() => child.emit("message", { type: "ready" }));
        return child;
      },
    });

    (window as unknown as { electronAPI?: unknown }).electronAPI = {
      serial: {
        status: () => bridge.getStatus(fakeEvent),
        registerPluginOwner: (payload: { moduleId: string; version: string }) =>
          authorizer.registerOwner({
            moduleId: payload.moduleId,
            version: payload.version,
            webContentsId: fakeSender.id,
          }),
        revokePluginOwner: async (ownerId: string) => {
          authorizer.revokeOwner(ownerId, { webContentsId: fakeSender.id });
          await bridge.releaseOwnerByHost(ownerId, "owner_revoked");
          return { ok: true };
        },
        requestProbeLease: () =>
          bridge.requestLease(fakeEvent, { ownerInstanceId: "host.hardware-probe" }),
        requestPluginLease: (ownerInstanceId: string) =>
          bridge.requestLease(fakeEvent, { ownerInstanceId }),
        open: (handle: string, opts: { baudRate?: number }) =>
          bridge.openLease(fakeEvent, handle, opts),
        write: (handle: string, bytes: Uint8Array) =>
          bridge.writeLease(fakeEvent, handle, new Uint8Array(bytes)),
        pauseLease: (handle: string) => bridge.pauseLease(fakeEvent, handle),
        handoff: (handle: string, opts: { nextOwnerInstanceId: string; trailingBytes?: Uint8Array }) =>
          bridge.handoffLease(fakeEvent, handle, {
            ...opts,
            trailingBytes: opts.trailingBytes ? new Uint8Array(opts.trailingBytes) : undefined,
          }),
        resumeLease: (handle: string) => bridge.resumeLease(fakeEvent, handle),
        close: (handle: string) => bridge.closeLease(fakeEvent, handle),
        releaseProbeLeases: () => bridge.releaseOwnerByHost("host.hardware-probe", "probe_released"),
        subscribeLease: (handle: string, listener: (payload: unknown) => void) => {
          const ch = leaseEventChannel(handle);
          let set = leaseListeners.get(ch);
          if (!set) {
            set = new Set();
            leaseListeners.set(ch, set);
          }
          set.add(listener);
          return () => {
            set?.delete(listener);
          };
        },
      },
    };

    const catalogBody: V3CatalogResponseDto = {
      verified: true,
      last_verified_at: "2026-12-19T00:00:00Z",
      host_native_api: "1.0.0",
      host_lumina_version: "2.0.1",
      effective_revocations: {},
      index: {
        schemaVersion: 3,
        sequence: 1,
        modules: [
          {
            moduleId: "lab.meter",
            publisher: "Lab",
            name: { "zh-CN": "实验室测色仪", "en-US": "Lab Meter" },
            summary: { "zh-CN": "测试", "en-US": "Test" },
            versions: [
              {
                version: "1.0.0",
                state: "active",
                sha256: "a".repeat(64),
                manifestSha256: "b".repeat(64),
                platforms: ["darwin", "win32", "linux", "web"],
                luminaVersion: { min: "2.0.0" },
                nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
                reviewScope: ["native-frontend", "hardware-match"],
                requiredCapabilities: ["ui", "serial"],
                hardwareMatch: { device_models: ["lab.box-v1"] },
                revocation: null,
              },
            ],
          },
        ],
      },
      installed: {
        "lab.meter": {
          module_id: "lab.meter",
          version: "1.0.0",
          source: "registry",
          enabled: true,
          intact: true,
          package_sha256: "a".repeat(64),
          manifest_sha256: "b".repeat(64),
        },
      },
    };

    globalThis.fetch = vi.fn(async () =>
      new Response(JSON.stringify(catalogBody), { status: 200 }),
    ) as typeof fetch;

    const reg = await authorizer.registerOwner({
      moduleId: "lab.meter",
      version: "1.0.0",
      webContentsId: fakeSender.id,
    });
    expect(reg.ok).toBe(true);
    let targetOwnerId = reg.ownerInstanceId;
    let attempt = 0;
    let releaseSpyCalls = 0;
    let handedOffLease: { close: () => Promise<void> } | null = null;

    render(
      <HardwareConnectBar
        language="zh"
        onSelectCandidate={async (_candidate, probe) => {
          attempt += 1;
          const origRelease = probe.release;
          probe.release = async () => {
            releaseSpyCalls += 1;
            await origRelease();
          };
          if (attempt === 1) {
            // Revoke right before handoffTo so handoff fails with serial_owner_unauthorized.
            authorizer.revokeOwner(targetOwnerId, { webContentsId: fakeSender.id });
            await probe.handoffTo(targetOwnerId);
            return { message: "unexpected" };
          }
          handedOffLease = await probe.handoffTo(targetOwnerId);
          return { message: "移交成功" };
        }}
      />,
    );

    const identifyBtn = await screen.findByRole("button", { name: /连接 \/ 识别测色硬件/ });
    await waitFor(() => expect(identifyBtn).not.toBeDisabled());

    // Round 1: identify succeeds, candidate click triggers handoffTo which fails due to revocation.
    fireEvent.click(identifyBtn);
    const connectBtn1 = await screen.findByRole("button", { name: "直接连接" });
    fireEvent.click(connectBtn1);

    await waitFor(() =>
      expect(screen.getByRole("status").textContent).toContain("serial_owner_unauthorized"),
    );
    expect(releaseSpyCalls).toBe(1);
    expect((await bridge.getStatus(fakeEvent)).activeLeaseCount).toBe(0);
    expect(screen.queryByRole("button", { name: "结束当前连接" })).toBeNull();
    await waitFor(() => expect(identifyBtn).not.toBeDisabled());

    // Round 2: re-register owner and immediately retry identify + handoff (no 15s wait, no serial_all_ports_busy).
    const reg2 = await authorizer.registerOwner({
      moduleId: "lab.meter",
      version: "1.0.0",
      webContentsId: fakeSender.id,
    });
    expect(reg2.ok).toBe(true);
    targetOwnerId = reg2.ownerInstanceId;

    fireEvent.click(identifyBtn);
    const connectBtn2 = await screen.findByRole("button", { name: "直接连接" });
    expect(screen.queryByRole("status")?.textContent ?? "").not.toContain("serial_all_ports_busy");
    fireEvent.click(connectBtn2);

    await waitFor(() =>
      expect(screen.getByRole("status").textContent).toContain("移交成功"),
    );
    expect((await bridge.getStatus(fakeEvent)).activeLeaseCount).toBe(1);
    expect(handedOffLease).not.toBeNull();
    await handedOffLease!.close();
    expect((await bridge.getStatus(fakeEvent)).activeLeaseCount).toBe(0);
    await bridge.dispose();
  });

  it("R8 P1: HardwareConnectBar disables other candidates during handoff, ignores late A failure without releasing or overwriting B, and bridge protects B across both revoke timings", async () => {
    const {
      createNativeSerialBridge,
      createHostSerialOwnerAuthorizer,
      createNativeSerialPortPicker,
      leaseEventChannel,
    } = nodeRequire("../../../../electron/native-serial-bridge.cjs");

    const leaseListeners = new Map<string, Set<(payload: unknown) => void>>();
    const sentEvents: Array<{ channel: string; payload: unknown }> = [];
    const fakeSender = Object.assign(new EventEmitter(), {
      id: 89,
      send: (channel: string, payload: unknown) => {
        sentEvents.push({ channel, payload });
        const set = leaseListeners.get(channel);
        if (set) {
          for (const listener of set) listener(payload);
        }
      },
      isDestroyed: () => false,
    });
    const fakeEvent = {
      sender: fakeSender,
      senderFrame: { url: "http://127.0.0.1:4174/" },
    };

    let workerCloseCalls = 0;
    class ConcurrentHelloWorker extends EventEmitter {
      postMessage(msg: { requestId?: string; command?: string; bytes?: Uint8Array }) {
        if (msg.command === "probe") {
          queueMicrotask(() =>
            this.emit("message", {
              requestId: msg.requestId,
              command: "probe",
              ok: true,
              value: { available: true },
            }),
          );
        } else if (msg.command === "list") {
          queueMicrotask(() =>
            this.emit("message", {
              requestId: msg.requestId,
              command: "list",
              ok: true,
              value: [{ path: "/dev/ttyUSB98", manufacturer: "Lab" }],
            }),
          );
        } else if (msg.command === "open") {
          queueMicrotask(() =>
            this.emit("message", { requestId: msg.requestId, command: "open", ok: true }),
          );
        } else if (msg.command === "write") {
          const text = msg.bytes ? new TextDecoder().decode(msg.bytes).trim() : "";
          queueMicrotask(() => {
            this.emit("message", { requestId: msg.requestId, command: "write", ok: true });
            try {
              const req = JSON.parse(text) as { type?: string; challenge?: string };
              if (req.type === "hello" && typeof req.challenge === "string") {
                const ack = `${JSON.stringify({
                  protocol: "lumina.hardware.hello",
                  version: 1,
                  type: "hello_ack",
                  challenge: req.challenge,
                  device_model: "lab.box-v1",
                })}\n`;
                this.emit("message", {
                  type: "data",
                  data: new TextEncoder().encode(ack),
                });
              }
            } catch {
              // ignore non-JSON writes
            }
          });
        } else if (msg.command === "close") {
          workerCloseCalls += 1;
          queueMicrotask(() =>
            this.emit("message", { requestId: msg.requestId, command: "close", ok: true }),
          );
        }
      }
      kill() {
        queueMicrotask(() => this.emit("exit", 0));
      }
    }

    let holdVerifyForModule: string | null = null;
    const holdGate: {
      onEntered: (() => void) | null;
      resolve: ((res: { ok: boolean; grantedCapabilities?: string[]; error?: string }) => void) | null;
    } = { onEntered: null, resolve: null };

    const authorizer = createHostSerialOwnerAuthorizer({
      probeOwnerId: "host.hardware-probe",
      issueHostOwnerId: true,
      verifyPluginOwner: async ({ moduleId }: { moduleId: string }) => {
        if (holdVerifyForModule && moduleId === holdVerifyForModule) {
          holdVerifyForModule = null;
          return await new Promise((resolve) => {
            holdGate.resolve = resolve;
            holdGate.onEntered?.();
          });
        }
        return { ok: true, grantedCapabilities: ["serial"] };
      },
    });
    const picker = createNativeSerialPortPicker({
      getLang: () => "zh",
      showMessageBox: async () => ({ response: 0 }),
    });
    const bridge = createNativeSerialBridge({
      isTrustedIpcSender: () => true,
      authorizeOwner: authorizer.authorizeOwner,
      pickPort: picker,
      spawnWorker: () => {
        const child = new ConcurrentHelloWorker();
        queueMicrotask(() => child.emit("message", { type: "ready" }));
        return child;
      },
    });

    (window as unknown as { electronAPI?: unknown }).electronAPI = {
      serial: {
        status: () => bridge.getStatus(fakeEvent),
        registerPluginOwner: (payload: { moduleId: string; version: string }) =>
          authorizer.registerOwner({
            moduleId: payload.moduleId,
            version: payload.version,
            webContentsId: fakeSender.id,
          }),
        revokePluginOwner: async (ownerId: string) => {
          authorizer.revokeOwner(ownerId, { webContentsId: fakeSender.id });
          await bridge.releaseOwnerByHost(ownerId, "owner_revoked");
          return { ok: true };
        },
        requestProbeLease: () =>
          bridge.requestLease(fakeEvent, { ownerInstanceId: "host.hardware-probe" }),
        requestPluginLease: (ownerInstanceId: string) =>
          bridge.requestLease(fakeEvent, { ownerInstanceId }),
        open: (handle: string, opts: { baudRate?: number }) =>
          bridge.openLease(fakeEvent, handle, opts),
        write: (handle: string, bytes: Uint8Array) =>
          bridge.writeLease(fakeEvent, handle, new Uint8Array(bytes)),
        pauseLease: (handle: string) => bridge.pauseLease(fakeEvent, handle),
        handoff: (handle: string, opts: { nextOwnerInstanceId: string; trailingBytes?: Uint8Array }) =>
          bridge.handoffLease(fakeEvent, handle, {
            ...opts,
            trailingBytes: opts.trailingBytes ? new Uint8Array(opts.trailingBytes) : undefined,
          }),
        resumeLease: (handle: string) => bridge.resumeLease(fakeEvent, handle),
        close: (handle: string) => bridge.closeLease(fakeEvent, handle),
        releaseProbeLeases: () => bridge.releaseOwnerByHost("host.hardware-probe", "probe_released"),
        subscribeLease: (handle: string, listener: (payload: unknown) => void) => {
          const ch = leaseEventChannel(handle);
          let set = leaseListeners.get(ch);
          if (!set) {
            set = new Set();
            leaseListeners.set(ch, set);
          }
          set.add(listener);
          return () => {
            set?.delete(listener);
          };
        },
      },
    };

    const twoCandidateCatalog: V3CatalogResponseDto = {
      verified: true,
      last_verified_at: "2026-12-19T00:00:00Z",
      host_native_api: "1.0.0",
      host_lumina_version: "2.0.1",
      effective_revocations: {},
      index: {
        schemaVersion: 3,
        sequence: 2,
        modules: [
          {
            moduleId: "lab.meter.a",
            publisher: "Lab",
            name: { "zh-CN": "测色仪 A", "en-US": "Meter A" },
            summary: { "zh-CN": "A", "en-US": "A" },
            versions: [
              {
                version: "1.0.0",
                state: "active",
                sha256: "a".repeat(64),
                manifestSha256: "b".repeat(64),
                platforms: ["darwin", "win32", "linux", "web"],
                luminaVersion: { min: "2.0.0" },
                nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
                reviewScope: ["native-frontend", "hardware-match"],
                requiredCapabilities: ["ui", "serial"],
                hardwareMatch: { device_models: ["lab.box-v1"] },
                revocation: null,
              },
            ],
          },
          {
            moduleId: "lab.meter.b",
            publisher: "Lab",
            name: { "zh-CN": "测色仪 B", "en-US": "Meter B" },
            summary: { "zh-CN": "B", "en-US": "B" },
            versions: [
              {
                version: "1.0.0",
                state: "active",
                sha256: "c".repeat(64),
                manifestSha256: "d".repeat(64),
                platforms: ["darwin", "win32", "linux", "web"],
                luminaVersion: { min: "2.0.0" },
                nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
                reviewScope: ["native-frontend", "hardware-match"],
                requiredCapabilities: ["ui", "serial"],
                hardwareMatch: { device_models: ["lab.box-v1"] },
                revocation: null,
              },
            ],
          },
        ],
      },
      installed: {
        "lab.meter.a": {
          module_id: "lab.meter.a",
          version: "1.0.0",
          source: "registry",
          enabled: true,
          intact: true,
          package_sha256: "a".repeat(64),
          manifest_sha256: "b".repeat(64),
        },
        "lab.meter.b": {
          module_id: "lab.meter.b",
          version: "1.0.0",
          source: "registry",
          enabled: true,
          intact: true,
          package_sha256: "c".repeat(64),
          manifest_sha256: "d".repeat(64),
        },
      },
    };

    globalThis.fetch = vi.fn(async () =>
      new Response(JSON.stringify(twoCandidateCatalog), { status: 200 }),
    ) as typeof fetch;

    const regA = await authorizer.registerOwner({
      moduleId: "lab.meter.a",
      version: "1.0.0",
      webContentsId: fakeSender.id,
    });
    const regB = await authorizer.registerOwner({
      moduleId: "lab.meter.b",
      version: "1.0.0",
      webContentsId: fakeSender.id,
    });
    expect(regA.ok).toBe(true);
    expect(regB.ok).toBe(true);

    let onSelectCalls = 0;
    let probeAReleaseCount = 0;
    let bLease: {
      write: (bytes: Uint8Array) => Promise<void>;
      close: () => Promise<void>;
      subscribe: (cb: (ev: { type: string }) => void) => () => void;
    } | null = null;
    let bClosedEvents = 0;

    render(
      <HardwareConnectBar
        language="zh"
        onSelectCandidate={async (candidate, probe) => {
          onSelectCalls += 1;
          if (candidate.module_id === "lab.meter.a") {
            const origRelease = probe.release;
            probe.release = async () => {
              probeAReleaseCount += 1;
              await origRelease();
            };
            await probe.handoffTo(regA.ownerInstanceId);
            return { message: "A 移交成功" };
          }
          const leased = await probe.handoffTo(regB.ownerInstanceId);
          bLease = leased;
          leased.subscribe((ev) => {
            if (ev.type === "closed") {
              bClosedEvents += 1;
            }
          });
          await leased.write(new Uint8Array([0x21, 0x22]));
          return { message: "B 移交成功" };
        }}
      />,
    );

    const identifyBtn = await screen.findByRole("button", { name: /连接 \/ 识别测色硬件/ });
    await waitFor(() => expect(identifyBtn).not.toBeDisabled());

    // 1. Identify device -> both candidates A and B appear
    fireEvent.click(identifyBtn);
    const connectBtns = await screen.findAllByRole("button", { name: "直接连接" });
    expect(connectBtns).toHaveLength(2);

    // 2. Click A and suspend its handoff catalog verification
    const enteredA = new Promise<void>((r) => {
      holdGate.onEntered = r;
    });
    holdVerifyForModule = "lab.meter.a";
    fireEvent.click(connectBtns[0]);
    await enteredA;

    // 3. While handoff A is in progress, ALL candidate buttons MUST be disabled and clicking B is ignored
    await waitFor(() => {
      expect((connectBtns[0] as HTMLButtonElement).disabled).toBe(true);
      expect((connectBtns[1] as HTMLButtonElement).disabled).toBe(true);
    });
    fireEvent.click(connectBtns[1]);
    expect(onSelectCalls).toBe(1);

    // 4. End current session while A is still suspended, re-identify, and connect B cleanly
    const endBtn = screen.getByRole("button", { name: "结束当前连接" });
    fireEvent.click(endBtn);
    await waitFor(() => expect(identifyBtn).not.toBeDisabled());
    const releaseCountBeforeB = probeAReleaseCount;

    fireEvent.click(identifyBtn);
    const connectBtnsRound2 = await screen.findAllByRole("button", { name: "直接连接" });
    fireEvent.click(connectBtnsRound2[1]);
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("B 移交成功"));
    expect((await bridge.getStatus(fakeEvent)).activeLeaseCount).toBe(1);
    expect(bLease).not.toBeNull();

    // 5. Revoke A and return A's stale valid catalog response -> A fails late
    authorizer.revokeOwner(regA.ownerInstanceId, { webContentsId: fakeSender.id });
    await bridge.releaseOwnerByHost(regA.ownerInstanceId, "owner_revoked");
    holdGate.resolve?.({ ok: true, grantedCapabilities: ["serial"] });
    await new Promise((r) => setTimeout(r, 20));

    // Late A failure MUST NOT call probe.release() again, MUST NOT overwrite B's UI status,
    // MUST NOT close B's lease, and B remains writable!
    expect(probeAReleaseCount).toBe(releaseCountBeforeB);
    expect(screen.getByRole("status").textContent).toBe("B 移交成功");
    expect((await bridge.getStatus(fakeEvent)).activeLeaseCount).toBe(1);
    expect(bClosedEvents).toBe(0);
    await expect(bLease!.write(new Uint8Array([0x23, 0x24]))).resolves.toBeUndefined();

    await bLease!.close();
    expect((await bridge.getStatus(fakeEvent)).activeLeaseCount).toBe(0);

    // 6. Also verify direct same-probe concurrent handoff (Timing 1 & Timing 2) via real probe.handoffTo
    for (const revokeBeforeB of [false, true]) {
      sentEvents.length = 0;
      workerCloseCalls = 0;
      const rA = await authorizer.registerOwner({
        moduleId: "lab.meter.a",
        version: "1.0.0",
        webContentsId: fakeSender.id,
      });
      const rB = await authorizer.registerOwner({
        moduleId: "lab.meter.b",
        version: "1.0.0",
        webContentsId: fakeSender.id,
      });
      const probeOutcome = await workshopSerialCoordinator.identifyHardwareOnDemand();
      expect(probeOutcome.status).toBe("identified");
      if (probeOutcome.status !== "identified") continue;

      const enteredRaceA = new Promise<void>((r) => {
        holdGate.onEntered = r;
      });
      holdVerifyForModule = "lab.meter.a";
      const handoffAPromise = probeOutcome.handoffTo(rA.ownerInstanceId);
      await enteredRaceA;

      if (revokeBeforeB) {
        authorizer.revokeOwner(rA.ownerInstanceId, { webContentsId: fakeSender.id });
        await bridge.releaseOwnerByHost(rA.ownerInstanceId, "owner_revoked");
      }

      const leasedB = await probeOutcome.handoffTo(rB.ownerInstanceId);
      let raceBClosed = 0;
      leasedB.subscribe((ev) => {
        if (ev.type === "closed") {
          raceBClosed += 1;
        }
      });
      await leasedB.write(new Uint8Array([0x31]));

      if (!revokeBeforeB) {
        authorizer.revokeOwner(rA.ownerInstanceId, { webContentsId: fakeSender.id });
        await bridge.releaseOwnerByHost(rA.ownerInstanceId, "owner_revoked");
        await leasedB.write(new Uint8Array([0x32]));
      }

      holdGate.resolve?.({ ok: true, grantedCapabilities: ["serial"] });
      await expect(handoffAPromise).rejects.toThrow("serial_owner_unauthorized");

      expect((await bridge.getStatus(fakeEvent)).activeLeaseCount).toBe(1);
      expect(workerCloseCalls).toBe(0);
      expect(raceBClosed).toBe(0);
      await expect(leasedB.write(new Uint8Array([0x33, 0x34]))).resolves.toBeUndefined();

      await leasedB.close();
      expect((await bridge.getStatus(fakeEvent)).activeLeaseCount).toBe(0);
      authorizer.revokeOwner(rB.ownerInstanceId, { webContentsId: fakeSender.id });
    }

    await bridge.dispose();
  });

  // -------------------------------------------------------------------------
  // R8 P2: HardwareConnectBar release mutex + sessionEpoch guard
  // -------------------------------------------------------------------------
  it("R8 P2: double-clicking end session disables end/candidate buttons during release and re-identifying a new port stays isolated", async () => {
    let releaseCalls = 0;
    const releaseGate: { resolve: (() => void) | null } = { resolve: null };
    let identifyRound = 0;

    vi.spyOn(workshopSerialCoordinator, "detectTransport").mockResolvedValue({
      transport: "web-serial",
    });
    vi.spyOn(workshopSerialCoordinator, "identifyHardwareOnDemand").mockImplementation(async () => {
      identifyRound += 1;
      if (identifyRound === 1) {
        return {
          status: "identified",
          identity: {
            deviceModel: "CM-R8-1",
            pluginIdHint: "lab.meter.r8",
          },
          release: async () => {
            releaseCalls += 1;
            await new Promise<void>((resolve) => {
              releaseGate.resolve = resolve;
            });
          },
          handoffTo: vi.fn(),
        } as unknown as Awaited<ReturnType<typeof workshopSerialCoordinator.identifyHardwareOnDemand>>;
      }
      return {
        status: "identified",
        identity: {
          deviceModel: "CM-R8-2",
          pluginIdHint: "lab.meter.r8",
        },
        release: async () => {},
        handoffTo: vi.fn(),
      } as unknown as Awaited<ReturnType<typeof workshopSerialCoordinator.identifyHardwareOnDemand>>;
    });

    const catalog: V3CatalogResponseDto = {
      verified: true,
      last_verified_at: "2026-12-19T00:00:00Z",
      host_native_api: "1.0.0",
      host_lumina_version: "2.0.1",
      effective_revocations: {},
      index: {
        schemaVersion: 3,
        sequence: 2,
        modules: [
          {
            moduleId: "lab.meter.r8",
            publisher: "Lab",
            name: { "zh-CN": "R8 测色仪", "en-US": "R8 Meter" },
            summary: { "zh-CN": "R8", "en-US": "R8" },
            versions: [
              {
                version: "1.0.0",
                state: "active",
                sha256: "a".repeat(64),
                manifestSha256: "b".repeat(64),
                platforms: ["darwin", "win32", "linux", "web"],
                luminaVersion: { min: "2.0.0" },
                nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
                reviewScope: ["native-frontend", "hardware-match"],
                requiredCapabilities: ["ui", "serial"],
                hardwareMatch: { device_models: ["CM-R8-1", "CM-R8-2"] },
                revocation: null,
              },
            ],
          },
        ],
      },
      installed: {
        "lab.meter.r8": {
          module_id: "lab.meter.r8",
          version: "1.0.0",
          source: "registry",
          enabled: true,
          intact: true,
          package_sha256: "a".repeat(64),
          manifest_sha256: "b".repeat(64),
        },
      },
    };
    globalThis.fetch = vi.fn(async () =>
      new Response(JSON.stringify(catalog), { status: 200 }),
    ) as typeof fetch;

    const onSelectCandidate = vi.fn(async (_candidate, probe) => ({
      message: `已连接 ${probe.identity.deviceModel}`,
    }));

    render(<HardwareConnectBar language="zh" onSelectCandidate={onSelectCandidate} />);

    const identifyBtn = await screen.findByRole("button", { name: /连接 \/ 识别测色硬件/ });
    await waitFor(() => expect(identifyBtn).not.toBeDisabled());

    // Round 1: identify CM-R8-1
    fireEvent.click(identifyBtn);
    const candidateBtn = await screen.findByRole("button", { name: "直接连接" });
    const endBtn = screen.getByRole("button", { name: "结束当前连接" });

    // Double-click "结束当前连接" while release is still in flight
    fireEvent.click(endBtn);
    fireEvent.click(endBtn);
    expect(releaseCalls).toBe(1);

    await waitFor(() => {
      expect((endBtn as HTMLButtonElement).disabled).toBe(true);
      expect((candidateBtn as HTMLButtonElement).disabled).toBe(true);
      expect((identifyBtn as HTMLButtonElement).disabled).toBe(true);
    });

    // Clicking candidate button during release must be ignored
    fireEvent.click(candidateBtn);
    expect(onSelectCandidate).not.toHaveBeenCalled();

    // Finish first release cleanly
    releaseGate.resolve?.();
    await waitFor(() => {
      expect(screen.getByRole("status").textContent).toBe("已释放当前识别会话。");
      expect((identifyBtn as HTMLButtonElement).disabled).toBe(false);
    });

    // Round 2: identify new port CM-R8-2 and connect cleanly
    fireEvent.click(identifyBtn);
    await screen.findByText(/设备型号：CM-R8-2/);
    const round2CandidateBtn = await screen.findByRole("button", { name: "直接连接" });
    fireEvent.click(round2CandidateBtn);

    await waitFor(() => {
      expect(onSelectCandidate).toHaveBeenCalledTimes(1);
      expect(screen.getByRole("status").textContent).toBe("已连接 CM-R8-2");
    });
  });
});
