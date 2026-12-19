import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { WorkshopSerialCoordinator, workshopSerialCoordinator } from "../serial/serialBridge";
import { workshopV3Runtime } from "../v3/loader";
import { ensureWorkshopV3Bootstrapped } from "../v3/bootstrap";
import { BUILTIN_FRAME_FORM_ID, BUILTIN_FRAME_PROVIDER_ID } from "../v3/builtin/frameReferencePlugin";
import { ConverterWorkshopFormSection } from "../v3/ConverterWorkshopFormSection";
import { WorkshopPanel } from "../WorkshopPanel";
import type { V3CatalogResponseDto } from "../v3/HardwareConnectBar";
import { useConverterStore } from "../../stores/converter";
import { useProjectSessionStore } from "../../stores/projectSessionStore";
import { useSettingsStore } from "../../stores/settingsStore";
import apiClient from "../../api/client";
import { ColorMode } from "../../api/types";
import {
  PROJECT_CONTAINER_VERSION,
  PROJECT_FORMAT,
  PROJECT_SCHEMA_VERSION,
  type ProjectSnapshot,
} from "../../project/types";

function makeOriginalSnapshot(projectId = "original"): ProjectSnapshot {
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

describe("Workshop v3 R4 Regressions (P1-04 / P1-05 / P1-10 / P1-11)", () => {
  const origFetch = globalThis.fetch;
  const origSerial = (navigator as unknown as { serial?: unknown }).serial;
  const origElectronApi = (window as unknown as { electronAPI?: unknown }).electronAPI;

  beforeEach(() => {
    useSettingsStore.setState({ language: "zh" });
    useProjectSessionStore.getState().reset();
    useConverterStore.setState({
      workshopForm: null,
      error: null,
      isLoading: false,
      sessionId: null,
    });
  });

  afterEach(async () => {
    cleanup();
    vi.restoreAllMocks();
    globalThis.fetch = origFetch;
    Object.defineProperty(navigator, "serial", {
      value: origSerial,
      configurable: true,
      writable: true,
    });
    (window as unknown as { electronAPI?: unknown }).electronAPI = origElectronApi;
    for (const inst of workshopV3Runtime.listActiveInstances()) {
      if (inst.manifest.id !== "builtin.picture-frame") {
        await workshopV3Runtime.dispose(inst.manifest.id);
      }
    }
  });

  it("P1-04: Web Streams partial conflicting ACK arriving at 4ms (90B) and finishing at 45ms is caught and closed without leaking", async () => {
    (window as unknown as { electronAPI?: unknown }).electronAPI = undefined;
    Object.defineProperty(window, "isSecureContext", {
      value: true,
      configurable: true,
    });
    let streamController: ReadableStreamDefaultController<Uint8Array> | null = null;
    let portClosed = false;

    const readable = new ReadableStream<Uint8Array>({
      start(ctrl) {
        streamController = ctrl;
      },
    });
    const writable = new WritableStream<Uint8Array>({
      write(chunk) {
        const text = new TextDecoder().decode(chunk).trim();
        const req = JSON.parse(text) as { challenge: string };
        const enc = new TextEncoder();
        const firstAck = enc.encode(
          `${JSON.stringify({
            protocol: "lumina.hardware.hello",
            version: 1,
            type: "hello_ack",
            challenge: req.challenge,
            device_model: "lab.model-one",
          })}\n`,
        );
        const secondAck = enc.encode(
          `${JSON.stringify({
            protocol: "lumina.hardware.hello",
            version: 1,
            type: "hello_ack",
            challenge: req.challenge,
            device_model: "lab.model-two",
          })}\n`,
        );
        // Send first ACK immediately, first 90 bytes of conflicting ACK at 4ms, tail at 45ms (crossing 25ms window!)
        streamController?.enqueue(firstAck);
        setTimeout(() => {
          streamController?.enqueue(secondAck.slice(0, 90));
        }, 4);
        setTimeout(() => {
          streamController?.enqueue(secondAck.slice(90));
        }, 45);
      },
    });

    const fakePort = {
      readable,
      writable,
      open: vi.fn(async () => {}),
      close: vi.fn(async () => {
        portClosed = true;
      }),
      getInfo: () => ({ usbVendorId: 0x1234, usbProductId: 0x5678 }),
    };

    Object.defineProperty(navigator, "serial", {
      value: {
        requestPort: vi.fn(async () => fakePort),
      },
      configurable: true,
      writable: true,
    });

    const coordinator = new WorkshopSerialCoordinator();
    const outcome = await coordinator.identifyHardwareOnDemand();
    expect(outcome).toEqual({
      status: "unidentified",
      reason: "conflicting_response",
    });
    expect(portClosed).toBe(true);
  });

  it("P1-05: desktop production preload path supports install -> activate -> direct connect via requestPluginLease & surfaces errors visibly", async () => {
    let requestPluginLeaseCalls = 0;
    let revokeOwnerCalls = 0;
    let receivedLeaseCount = 0;
    let disposedCount = 0;
    let nextPluginLeaseShouldFail = false;

    const hostIssuedOwnerId = "host-serial:lab.meter@1.0.0:abcdef1234567890abcdef12";

    (window as unknown as { electronAPI?: unknown }).electronAPI = {
      serial: {
        status: vi.fn(async () => ({ status: "ready", activeLeaseCount: 0 })),
        requestProbeLease: vi.fn(async () => ({
          status: "leased",
          leaseHandle: "probe-lease-handle-00000001",
          ownerInstanceId: "host.hardware-probe",
          generation: 1,
          displayLabel: "COM9",
        })),
        requestPluginLease: vi.fn(async (ownerId: string) => {
          requestPluginLeaseCalls += 1;
          expect(ownerId).toBe(hostIssuedOwnerId);
          if (nextPluginLeaseShouldFail) {
            return { status: "error", error: "serial_port_busy" };
          }
          return {
            status: "leased",
            leaseHandle: "plugin-lease-handle-00000002",
            ownerInstanceId: ownerId,
            generation: 2,
            displayLabel: "COM9",
          };
        }),
        registerPluginOwner: vi.fn(async () => ({
          ok: true,
          ownerInstanceId: hostIssuedOwnerId,
          grantedCapabilities: ["ui", "serial"],
          error: null,
        })),
        revokePluginOwner: vi.fn(async (ownerId: string) => {
          revokeOwnerCalls += 1;
          expect(ownerId).toBe(hostIssuedOwnerId);
          return { ok: true };
        }),
        open: vi.fn(async () => ({ status: "ok" })),
        write: vi.fn(async () => ({ status: "ok" })),
        pauseLease: vi.fn(async () => ({ status: "ok" })),
        handoff: vi.fn(async () => ({ status: "ok" })),
        resumeLease: vi.fn(async () => ({ status: "ok" })),
        close: vi.fn(async () => ({ status: "ok" })),
        releaseProbeLeases: vi.fn(async () => ({ status: "ok" })),
        subscribeLease: vi.fn(() => () => {}),
      },
    };

    const catalogBody: V3CatalogResponseDto = {
      verified: true,
      last_verified_at: "2026-12-19T00:00:00Z",
      host_native_api: "1.0.0",
      host_lumina_version: "2.0.1",
      index: {
        schemaVersion: 3,
        sequence: 1,
        modules: [
          {
            moduleId: "lab.meter",
            publisher: "Lab",
            name: { "zh-CN": "Lab Meter", "en-US": "Lab Meter" },
            summary: { "zh-CN": "s", "en-US": "s" },
            versions: [
              {
                version: "1.0.0",
                sha256: "a".repeat(64),
                manifestSha256: "b".repeat(64),
                nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
                luminaVersion: { min: "2.0.0" },
                requiredCapabilities: ["ui", "serial"],
                platforms: ["web", "darwin", "win32", "linux"],
                hardwareMatch: { device_models: ["lab.box-v1"] },
                reviewScope: ["native-frontend", "hardware-match"],
                state: "active",
                revocation: null,
              },
            ],
          },
        ],
      },
      effective_revocations: {},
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

    globalThis.fetch = vi.fn(async () => new Response(JSON.stringify(catalogBody), { status: 200 })) as unknown as typeof fetch;

    const realActivate = workshopV3Runtime.activate.bind(workshopV3Runtime);
    vi.spyOn(workshopV3Runtime, "activate").mockImplementation((manifest) =>
      realActivate(manifest, {
        moduleLoader: async () => ({
          activate() {},
          onSerialLease() {
            receivedLeaseCount += 1;
          },
          dispose() {
            disposedCount += 1;
          },
        }),
      }),
    );

    vi.spyOn(workshopSerialCoordinator, "identifyHardwareOnDemand").mockResolvedValue({
      status: "identified",
      identity: { deviceModel: "lab.box-v1", pluginIdHint: null },
      displayLabel: "COM9",
      handoffTo: vi.fn(),
      release: vi.fn(async () => {}),
    });

    // First catalog call shows not yet installed so UI offers "安装并连接"; after install, shows installed
    let installedNow = false;
    globalThis.fetch = vi.fn(async () => {
      const payload = {
        ...catalogBody,
        installed: installedNow ? catalogBody.installed : {},
      };
      return new Response(JSON.stringify(payload), { status: 200 });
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

    render(<WorkshopPanel api={mockApi as never} runtimeMode="desktop-secure" />);

    const identifyBtn = await screen.findByRole("button", { name: /连接 \/ 识别测色硬件/ });
    await waitFor(() => expect(identifyBtn).not.toBeDisabled());
    fireEvent.click(identifyBtn);

    const installBtn = await screen.findByRole("button", { name: /安装并连接/ });
    fireEvent.click(installBtn);

    await waitFor(() => expect(mockApi.installRegistry).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("已安装并激活"));

    // 1. Direct connect succeeds via requestPluginLease with host-issued ownerInstanceId!
    const directBtn = screen.getByRole("button", { name: /已知插件，直接连接/ });
    fireEvent.click(directBtn);
    await waitFor(() => expect(requestPluginLeaseCalls).toBe(1));
    await waitFor(() => expect(receivedLeaseCount).toBe(1));
    expect(screen.getByRole("status").textContent).toContain("已将串口直连至 lab.meter");

    // 2. When direct connect fails, UI shows clear actionable error (never silently swallowed!)
    nextPluginLeaseShouldFail = true;
    fireEvent.click(directBtn);
    await waitFor(() => expect(requestPluginLeaseCalls).toBe(2));
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("serial_port_busy"));

    // 3. Disposing plugin revokes host-issued ownerInstanceId & disposes runtime
    const disposeBtn = screen.getByRole("button", { name: /停用并释放插件/ });
    fireEvent.click(disposeBtn);
    await waitFor(() => expect(disposedCount).toBe(1));
    await waitFor(() => expect(revokeOwnerCalls).toBeGreaterThanOrEqual(1));
  });

  it("P1-10: real ProjectSessionStore fork & switch creates new activeProjectId, increments runtimeEpoch, and preserves original workshopForm", () => {
    const origSnap = makeOriginalSnapshot("original");
    useProjectSessionStore.getState().activate(origSnap, {
      savedRevisionId: origSnap.manifest.revisionId,
      dirty: false,
    });
    const epochBefore = useProjectSessionStore.getState().runtimeEpoch;
    const missingForm = {
      formId: "thirdparty.missing-frame",
      providerId: "thirdparty.missing",
      providerVersion: "1.0.0",
      schemaVersion: 1,
      params: { borderWidthMm: 9 },
      managedAssetRefs: [],
    };
    useConverterStore.setState({ workshopForm: missingForm });

    render(<ConverterWorkshopFormSection />);

    // Step 1: Click "复制为基础平面项目" -> original project & workshopForm MUST stay untouched
    fireEvent.click(screen.getByRole("button", { name: /复制为基础平面项目/ }));
    expect(useProjectSessionStore.getState().activeProjectId).toBe("original");
    expect(useConverterStore.getState().workshopForm?.formId).toBe("thirdparty.missing-frame");

    // Step 2: Click "打开新建的基础平面副本" -> MUST switch to new independent project session!
    fireEvent.click(screen.getByRole("button", { name: /打开新建的基础平面副本/ }));
    const after = useProjectSessionStore.getState();
    expect(after.activeProjectId).not.toBe("original");
    expect(after.activeProjectId).toMatch(/^flat-copy-/);
    expect(after.runtimeEpoch).toBeGreaterThan(epochBefore);
    expect(after.snapshot).not.toBe(origSnap);
    expect(after.snapshot?.project.sourceProjectId).toBe("original");
    expect(after.snapshot?.documents.converter?.payload.workshopForm).toBeNull();
    expect(useConverterStore.getState().workshopForm).toBeNull();

    // Step 3: Original project snapshot is preserved intact with original workshopForm and can be re-opened!
    const preserved = after.preservedSnapshots["original"];
    expect(preserved).toBeDefined();
    expect(
      (preserved.documents.converter?.payload.workshopForm as { formId?: string } | null)?.formId,
    ).toBe("thirdparty.missing-frame");

    const reopened = useProjectSessionStore.getState().reopenPreservedProject("original");
    expect(reopened?.manifest.projectId).toBe("original");
    expect(useProjectSessionStore.getState().activeProjectId).toBe("original");
  });

  it("P1-11: submitPreview sends valid JSON-encoded workshop_form_plan in FormData when built-in picture frame is enabled", async () => {
    ensureWorkshopV3Bootstrapped();

    const capturedFormData: FormData[] = [];
    const origAdapter = apiClient.defaults.adapter;
    apiClient.defaults.adapter = async (config) => {
      if (config.data instanceof FormData) {
        capturedFormData.push(config.data);
      }
      return {
        data: {
          session_id: "sess-r4-p1-11",
          status: "ok",
          message: "ok",
          preview_url: "/api/files/preview.png",
          palette: [],
          dimensions: { width: 80, height: 48 },
        },
        status: 200,
        statusText: "OK",
        headers: {},
        config,
      };
    };

    try {
      const dummyPng = new File([new Uint8Array([137, 80, 78, 71])], "red.png", { type: "image/png" });
      useConverterStore.setState({
        imageFile: dummyPng,
        source_version: "legacy",
        lut_name: "bambulab_pla_basic_rybw",
        color_mode: ColorMode.FOUR_COLOR_RYBW,
        target_width_mm: 40,
        aspectRatio: 80 / 48,
        spacer_thick: 1.2,
        face_orientation: "up",
        workshopForm: {
          formId: BUILTIN_FRAME_FORM_ID,
          providerId: BUILTIN_FRAME_PROVIDER_ID,
          providerVersion: "1.0.0",
          schemaVersion: 1,
          params: {
            borderWidthMm: 8,
            backplateThicknessMm: 1.6,
            hangingHoleDiameterMm: 4,
            frameSlotIndex: 1,
          },
          managedAssetRefs: [],
        },
      });

      await useConverterStore.getState().submitPreview();

      expect(capturedFormData.length).toBeGreaterThanOrEqual(1);
      const fd = capturedFormData[0];
      expect(fd.get("target_width_mm")).toBe("40");
      const rawPlan = fd.get("workshop_form_plan");
      expect(typeof rawPlan).toBe("string");
      expect(rawPlan).not.toBe("[object Object]");
      const parsed = JSON.parse(String(rawPlan)) as {
        formId: string;
        boundingBoxMm?: { width?: number; height?: number; depth?: number };
      };
      expect(parsed.formId).toBe(BUILTIN_FRAME_FORM_ID);
      expect(parsed.boundingBoxMm?.width).toBeCloseTo(56, 3);
      expect(parsed.boundingBoxMm?.height).toBeCloseTo(40, 3);
      expect(parsed.boundingBoxMm?.depth).toBeCloseTo(2.8, 3);
    } finally {
      apiClient.defaults.adapter = origAdapter;
    }
  });
});
