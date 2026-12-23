import { describe, it, expect, beforeEach, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useSettingsStore } from "../../stores/settingsStore";
import { useConverterStore } from "../../stores/converter";
import { useProjectSessionStore } from "../../stores/projectSessionStore";
import { reopenPreservedProject } from "../../project/controller";
import { ConverterWorkshopFormSection } from "../v3/ConverterWorkshopFormSection";
import { ensureWorkshopV3Bootstrapped } from "../v3/bootstrap";
import { workshopV3Registry } from "../v3/registry";
import { workshopV3Runtime } from "../v3/loader";
import {
  buildWorkflowSnapshotFromConverter,
  generateActiveFormPlan,
  resolveConverterWorkflowRevision,
} from "../v3/workflowBridge";
import { createV3HostApi } from "../v3/hostApi";
import { workshopSerialCoordinator } from "../serial/serialBridge";
import { WORKFLOW_PLAN_VERSION } from "../v3/workflowTypes";

describe("PR #417 R2 audit regressions", () => {
  beforeEach(async () => {
    useSettingsStore.setState({ language: "en" });
    useConverterStore.setState({ workshopForm: null });
    await ensureWorkshopV3Bootstrapped();
  });

  it("renders built-in picture frame in English with zero CJK characters and switches to Chinese cleanly", async () => {
    useSettingsStore.setState({ language: "en" });
    const { container, rerender } = render(<ConverterWorkshopFormSection />);
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Mounted Picture Frame" })).toBeTruthy();
    });
    expect(container.textContent).not.toMatch(/[\u4e00-\u9fff]/);
    fireEvent.click(screen.getByRole("button", { name: "Mounted Picture Frame" }));
    const border = screen.getByRole("spinbutton", { name: "Border (mm)" });
    fireEvent.change(border, { target: { value: "3" } });
    const hole = screen.getByRole("spinbutton", { name: "Hole diameter (max 1 mm)" }) as HTMLInputElement;
    expect(hole.max).toBe("1");
    expect(hole.valueAsNumber).toBe(1);
    fireEvent.change(border, { target: { value: "2" } });
    expect(hole.valueAsNumber).toBe(0);
    expect(hole.disabled).toBe(true);

    useSettingsStore.setState({ language: "zh" });
    rerender(<ConverterWorkshopFormSection />);
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "装裱画框" })).toBeTruthy();
    });
  });

  it("prevents short providerId hijacking across modules and advances workflow revision monotonically", async () => {
    const unregOther = workshopV3Registry.registerWorkflowProvider(
      "other.module@1.0.0#1",
      "other.module",
      "1.0.0",
      {
        id: "shared-provider",
        formId: "orig.module/custom-form",
        version: "1.0.0",
        schemaVersion: 1,
        defaultParams: {},
        generatePlan: (snap) => ({
          planVersion: WORKFLOW_PLAN_VERSION,
          formId: "orig.module/custom-form",
          providerId: "other.module/shared-provider",
          providerVersion: "1.0.0",
          sourceRevision: snap.revision,
          coordinateUnit: "mm",
          positiveFace: "front",
          contentLayers: [],
          parts: [],
          boundingBoxMm: { width: 10, height: 10, depth: 1 },
        }),
      },
    );
    try {
      const matched = workshopV3Registry.getMatchingProvider({
        formId: "orig.module/custom-form",
        providerId: "shared-provider",
        providerVersion: "1.0.0",
        schemaVersion: 1,
        params: {},
        managedAssetRefs: [],
      });
      expect(matched).toBeNull();
    } finally {
      unregOther();
    }

    const rev1 = resolveConverterWorkflowRevision({
      target_width_mm: 50,
      face_orientation: "up",
      layer_height_mm: 0.08,
      workshopForm: null,
    });
    const rev2 = resolveConverterWorkflowRevision({
      target_width_mm: 60,
      face_orientation: "up",
      layer_height_mm: 0.08,
      workshopForm: null,
    });
    expect(rev2).toBeGreaterThan(rev1);
  });

  it("rejects form plan if provider instance is revoked while generatePlan awaits", async () => {
    let resolveDeferred!: () => void;
    const gate = new Promise<void>((r) => {
      resolveDeferred = r;
    });
    const unreg = workshopV3Registry.registerWorkflowProvider(
      "temp.mod@1.0.0#1",
      "temp.mod",
      "1.0.0",
      {
        id: "temp.mod/async-form-v1",
        formId: "temp.mod/async-form",
        version: "1.0.0",
        schemaVersion: 1,
        defaultParams: {},
        async generatePlan(snap) {
          await gate;
          return {
            planVersion: WORKFLOW_PLAN_VERSION,
            formId: "temp.mod/async-form",
            providerId: "temp.mod/async-form-v1",
            providerVersion: "1.0.0",
            sourceRevision: snap.revision,
            coordinateUnit: "mm",
            positiveFace: "front",
            contentLayers: [],
            parts: [],
            boundingBoxMm: { width: 10, height: 10, depth: 1 },
          };
        },
      },
    );

    const snapshot = buildWorkflowSnapshotFromConverter(
      {
        imageFile: null,
        target_width_mm: 40,
        target_height_mm: 40,
        face_orientation: "up",
        layer_height_mm: 0.08,
        workshopForm: {
          formId: "temp.mod/async-form",
          providerId: "temp.mod/async-form-v1",
          providerVersion: "1.0.0",
          schemaVersion: 1,
          params: {},
          managedAssetRefs: [],
        },
      },
      7,
    );

    const pending = generateActiveFormPlan(snapshot, new AbortController().signal);
    unreg();
    resolveDeferred();
    await expect(pending).rejects.toThrow(/revoked or replaced/i);
  });

  it("closes and removes serial lease when onSerialLease callback throws after handoff", async () => {
    const closeSpy = vi.fn(async () => {});
    const modId = "builtin.throwing-serial-test";
    workshopV3Runtime.registerBuiltinModule(modId, {
      activate() {},
      onSerialLease() {
        throw new Error("plugin_callback_boom");
      },
    });
    const instKey = await workshopV3Runtime.activate({
      manifestVersion: 3,
      id: modId,
      version: "1.0.0",
      entry: "index.js",
      nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
      requiredCapabilities: ["serial"],
      source: "builtin",
    });

    const fakeLease = {
      leaseId: "lease-throw-1",
      ownerInstanceId: instKey,
      generation: 1,
      transport: "web-serial" as const,
      displayLabel: "Test Port",
      isOpen: true,
      write: async () => {},
      subscribe: () => () => {},
      close: closeSpy,
    };

    await expect(workshopV3Runtime.attachSerialLease(modId, fakeLease)).rejects.toThrow(
      "plugin_callback_boom",
    );
    expect(closeSpy).toHaveBeenCalledTimes(1);
    await workshopV3Runtime.dispose(modId);
  });

  it("uses bound desktop serial owner ID for connectDirect and revokes it on closeResources", async () => {
    const hostOwnerId = "host-serial:lab.meter@1.0.0:deadbeef";
    const closeSpy = vi.fn(async () => {});
    const connectSpy = vi.spyOn(workshopSerialCoordinator, "connectDirect").mockResolvedValue({
      status: "connected",
      lease: {
        leaseId: "lease-desktop-1",
        ownerInstanceId: hostOwnerId,
        generation: 1,
        transport: "desktop-native",
        displayLabel: "Desktop Port",
        isOpen: true,
        write: async () => {},
        subscribe: () => () => {},
        close: closeSpy,
      },
    });
    const releaseSpy = vi.spyOn(workshopSerialCoordinator, "releaseOwner").mockResolvedValue(undefined);

    const managed = createV3HostApi({
      instanceKey: "lab.meter@1.0.0#1",
      moduleId: "lab.meter",
      version: "1.0.0",
      grantedCapabilities: new Set(["serial"]),
    });
    managed.bindDesktopSerialOwner(hostOwnerId);

    const lease = await managed.api.serial.connectDirect();
    expect(connectSpy).toHaveBeenCalledWith(hostOwnerId, undefined);
    expect(lease.ownerInstanceId).toBe(hostOwnerId);

    await managed.revokeAndCleanup();
    expect(closeSpy).toHaveBeenCalledTimes(1);
    expect(releaseSpy).toHaveBeenCalledWith(hostOwnerId);

    connectSpy.mockRestore();
    releaseSpy.mockRestore();
  });

  it("prompts before discarding dirty flat copy edits when reopening preserved original project", () => {
    const session = useProjectSessionStore.getState();
    const initialSnapshot = {
      manifest: {
        formatVersion: 1,
        projectId: "proj-orig-1",
        revisionId: "rev-orig-1",
        name: "Original Project",
        createdAt: "2026-12-19T00:00:00.000Z",
        updatedAt: "2026-12-19T00:00:00.000Z",
        workflowKinds: ["converter"],
        entryDocumentId: "converter",
        documents: [],
        resources: [],
        thumbnail: null,
        requiredCapabilities: [],
        degradedFields: [],
        warnings: [],
      },
      project: {
        projectId: "proj-orig-1",
        revisionId: "rev-orig-1",
        name: "Original Project",
        workflowKinds: ["converter"],
        entryDocumentId: "converter",
        documentIds: ["converter"],
        resourceRefs: [],
      },
      documents: {
        converter: {
          documentId: "converter",
          kind: "converter",
          schemaVersion: 2,
          payload: {},
          inputRevisionIds: [],
          resourceRefs: [],
          requiredCapabilities: [],
        },
      },
      assets: {},
      thumbnail: null,
    };
    session.activate(initialSnapshot as never, { dirty: false });
    const { originalProjectId, forkedSnapshot } = session.forkAsNewProject({
      copyId: "flat-dirty-check",
      copyNameSuffix: " (Flat Copy)",
    });
    expect(originalProjectId).toBe("proj-orig-1");
    session.activate(forkedSnapshot, { dirty: true });

    const declined = reopenPreservedProject(originalProjectId!, {
      confirmDiscard: () => false,
    });
    expect(declined).toBeNull();
    expect(useProjectSessionStore.getState().activeProjectId).toBe(forkedSnapshot.project.projectId);

    const accepted = reopenPreservedProject(originalProjectId!, {
      confirmDiscard: () => true,
    });
    expect(accepted?.project.projectId).toBe(originalProjectId);
    // Flat copy snapshot was preserved before switching back
    expect(
      useProjectSessionStore.getState().preservedSnapshots[forkedSnapshot.project.projectId],
    ).toBeDefined();
  });

  it("P1-N3: serial releaseAll preserves host authorization for reconnect, while dispose revokes it", async () => {
    const { createV3HostApi } = await import("../v3/hostApi");
    const authorizedOwners = new Set<string>(["host-serial:lab.meter@1.0.0:abc123"]);
    const closedLeaseIds: string[] = [];
    let leaseSeq = 0;

    const fakeDesktopSerial = {
      getTransportStatus: async () => ({ transport: "desktop-native" }),
      listPorts: async () => [],
      requestPluginLease: async (ownerInstanceId: string) => {
        if (!authorizedOwners.has(ownerInstanceId)) {
          return { status: "error", error: "serial_owner_unauthorized" };
        }
        leaseSeq += 1;
        return {
          status: "leased",
          leaseHandle: `lease-${leaseSeq}`,
          generation: leaseSeq,
          displayLabel: "Mock Meter",
        };
      },
      open: async () => ({ status: "ok" }),
      subscribeLease: () => () => {},
      write: async () => ({ ok: true }),
      close: async (leaseId: string) => {
        closedLeaseIds.push(leaseId);
        return { ok: true };
      },
      revokePluginOwner: async (ownerInstanceId: string) => {
        authorizedOwners.delete(ownerInstanceId);
        return { ok: true };
      },
    };

    const win = window as unknown as { electronAPI?: { serial?: unknown } };
    const prevElectronApi = win.electronAPI;
    win.electronAPI = { serial: fakeDesktopSerial };
    try {
      const host = createV3HostApi({
        moduleId: "lab.meter",
        version: "1.0.0",
        instanceKey: "lab.meter@1.0.0#1",
        grantedCapabilities: new Set(["serial"]),
      });
      host.bindDesktopSerialOwner("host-serial:lab.meter@1.0.0:abc123");

      // 1. Initial connect succeeds
      const firstLease = await host.api.serial.connectDirect({ baudRate: 115200 });
      expect(firstLease.leaseId).toBe("lease-1");

      // 2. releaseAll closes active lease WITHOUT revoking host owner authorization
      await host.api.serial.releaseAll();
      expect(closedLeaseIds).toContain("lease-1");
      expect(authorizedOwners.has("host-serial:lab.meter@1.0.0:abc123")).toBe(true);

      // 3. Reconnect on the same instance succeeds
      const secondLease = await host.api.serial.connectDirect({ baudRate: 115200 });
      expect(secondLease.leaseId).toBe("lease-2");

      // 4. dispose / revokeAndCleanup strictly revokes host owner authorization
      await host.revokeAndCleanup();
      expect(authorizedOwners.has("host-serial:lab.meter@1.0.0:abc123")).toBe(false);
      await expect(
        fakeDesktopSerial.requestPluginLease("host-serial:lab.meter@1.0.0:abc123"),
      ).resolves.toMatchObject({ status: "error", error: "serial_owner_unauthorized" });
    } finally {
      win.electronAPI = prevElectronApi;
    }
  });

  it("P1-6: buildPreviewParamsWithWorkshopForm rejects stale async plan when parameters change mid-flight", async () => {
    const { buildPreviewParamsWithWorkshopForm } = await import("../../stores/converter/requests");
    const { useConverterStore } = await import("../../stores/converter/store");
    const { useSettingsStore } = await import("../../stores/settingsStore");
    const { workshopV3Registry } = await import("../v3/registry");

    let resolvePlan!: (value: unknown) => void;
    const asyncPlanPromise = new Promise((resolve) => {
      resolvePlan = resolve;
    });

    const moduleId = "lab.stale-check";
    const instanceKey = `${moduleId}@1.0.0#1`;
    const formId = `${moduleId}/async-form`;
    const providerId = `${moduleId}/async-provider`;
    workshopV3Registry.registerWorkflowProvider(instanceKey, moduleId, "1.0.0", {
      id: providerId,
      formId,
      version: "1.0.0",
      schemaVersion: 1,
      defaultParams: {},
      async generatePlan(snapshot) {
        await asyncPlanPromise;
        return {
          planVersion: 1,
          formId,
          providerId,
          providerVersion: "1.0.0",
          sourceRevision: snapshot.revision,
          coordinateUnit: "mm",
          positiveFace: "front",
          contentLayers: [],
          parts: [],
          boundingBoxMm: { width: snapshot.targetWidthMm, height: snapshot.targetHeightMm, depth: 2 },
        };
      },
    });

    try {
      useConverterStore.setState({
        target_width_mm: 40,
        workshopForm: {
          formId,
          providerId,
          providerVersion: "1.0.0",
          schemaVersion: 1,
          params: {},
          managedAssetRefs: [],
        },
      });
      const initialState = useConverterStore.getState();
      const sourceParams = {
        source_kind: "lut" as const,
        lut_name: "test.npy",
        color_mode: "4-Color" as const,
      };
      const pending = buildPreviewParamsWithWorkshopForm(
        initialState,
        useSettingsStore.getState(),
        sourceParams as never,
        [],
        undefined,
        () => useConverterStore.getState(),
      );

      // Mutate target width while async plan generation is in-flight
      await Promise.resolve();
      useConverterStore.getState().setTargetWidthMm(85);
      resolvePlan(undefined);

      await expect(pending).rejects.toThrow(/Document revision changed/);
    } finally {
      workshopV3Registry.revokeInstance(instanceKey);
    }
  });

  it("P1-11: verifyV3ModuleBeforeHandoff propagates custom .mjs entry from /v3/catalog", async () => {
    const { verifyV3ModuleBeforeHandoff } = await import("../v3/HardwareConnectBar");
    const mockFetch = vi.fn(async () => ({
      ok: true,
      status: 200,
      json: async () => ({
        verified: true,
        last_verified_at: "2026-12-19T00:00:00Z",
        host_native_api: "1.0.0",
        host_lumina_version: "2.0.0",
        index: {
          modules: [
            {
              moduleId: "lab.mjsmeter",
              publisher: "Lab",
              name: { "zh-CN": "MJS", "en-US": "MJS" },
              summary: { "zh-CN": "MJS", "en-US": "MJS" },
              versions: [
                {
                  version: "1.0.0",
                  sha256: "a".repeat(64),
                  manifestSha256: "b".repeat(64),
                  nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
                  luminaVersion: { min: "2.0.0" },
                  state: "active",
                },
              ],
            },
          ],
        },
        effective_revocations: {},
        installed: {
          "lab.mjsmeter": {
            module_id: "lab.mjsmeter",
            version: "1.0.0",
            source: "registry",
            enabled: true,
            intact: true,
            package_sha256: "a".repeat(64),
            manifest_sha256: "b".repeat(64),
            entry: "plugin.mjs",
          },
        },
      }),
    }));

    const verified = await verifyV3ModuleBeforeHandoff(
      "lab.mjsmeter",
      "1.0.0",
      null,
      mockFetch as unknown as typeof fetch,
    );
    expect(verified.ok).toBe(true);
    expect(verified.entry).toBe("plugin.mjs");
  });

  it("P2-N4: HardwareConnectBar End Current Session aborts pending catalog fetch and unlocks button", async () => {
    const { HardwareConnectBar } = await import("../v3/HardwareConnectBar");
    const { workshopSerialCoordinator } = await import("../serial/serialBridge");

    let catalogSignal: AbortSignal | undefined;
    let resolveCatalog!: (value: Response) => void;
    const releaseSpy = vi.fn(async () => {});

    const detectSpy = vi
      .spyOn(workshopSerialCoordinator, "detectTransport")
      .mockResolvedValue({ transport: "web-serial" });
    const identifySpy = vi
      .spyOn(workshopSerialCoordinator, "identifyHardwareOnDemand")
      .mockResolvedValue({
        status: "identified",
        identity: {
          protocol: "lumina-hello",
          version: 1,
          deviceModel: "lab.box-v1",
          firmwareVersion: "1.0.0",
        },
        release: releaseSpy,
        handoffTo: vi.fn(),
      } as never);

    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation((_input, init) => {
      catalogSignal = init?.signal ?? undefined;
      return new Promise<Response>((resolve) => {
        resolveCatalog = resolve;
      });
    });

    try {
      const { findByRole, getByRole, queryByRole } = render(
        <HardwareConnectBar language="en" onSelectCandidate={vi.fn()} />,
      );

      const connectBtn = (await findByRole("button", {
        name: "Connect / Identify Colorimeter",
      })) as HTMLButtonElement;
      expect(connectBtn.disabled).toBe(false);

      fireEvent.click(connectBtn);

      // End Current Session button appears while catalog request is still pending
      const endBtn = await findByRole("button", { name: "End Current Session" });
      expect(catalogSignal).toBeDefined();
      expect(catalogSignal?.aborted).toBe(false);

      fireEvent.click(endBtn);

      await waitFor(() => {
        expect(catalogSignal?.aborted).toBe(true);
        expect(releaseSpy).toHaveBeenCalledTimes(1);
        expect(queryByRole("button", { name: "End Current Session" })).toBeNull();
        const unlockedBtn = getByRole("button", {
          name: "Connect / Identify Colorimeter",
        }) as HTMLButtonElement;
        expect(unlockedBtn.disabled).toBe(false);
      });

      // Late catalog response after abort must not pollute UI or re-lock button
      resolveCatalog({
        ok: true,
        status: 200,
        json: async () => ({
          verified: true,
          last_verified_at: null,
          host_native_api: "1.0.0",
          host_lumina_version: "2.0.0",
          index: { modules: [] },
          effective_revocations: {},
          installed: {},
        }),
      } as unknown as Response);
      await Promise.resolve();
      const stillUnlocked = getByRole("button", {
        name: "Connect / Identify Colorimeter",
      }) as HTMLButtonElement;
      expect(stillUnlocked.disabled).toBe(false);
    } finally {
      detectSpy.mockRestore();
      identifySpy.mockRestore();
      fetchSpy.mockRestore();
    }
  });

  it("N1: legacy bare mounted-frame-v1 providerId matches builtin.picture-frame/mounted-frame-v1", async () => {
    const { ensureWorkshopV3Bootstrapped } = await import("../v3/bootstrap");
    const { workshopV3Registry } = await import("../v3/registry");
    const { BUILTIN_FRAME_FORM_ID, BUILTIN_FRAME_PROVIDER_ID } = await import(
      "../v3/builtin/frameReferencePlugin"
    );

    await ensureWorkshopV3Bootstrapped();
    const matched = workshopV3Registry.getMatchingProvider({
      formId: BUILTIN_FRAME_FORM_ID,
      providerId: "mounted-frame-v1",
      providerVersion: "1.0.0",
      schemaVersion: 1,
      params: { borderWidthMm: 8, backplateThicknessMm: 1.6, hangingHoleDiameterMm: 4, frameSlotIndex: 0 },
      managedAssetRefs: [],
    });
    expect(matched).not.toBeNull();
    expect(matched?.qualifiedId).toBe(BUILTIN_FRAME_PROVIDER_ID);
  });
});
