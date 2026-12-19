import { describe, it, expect, beforeEach, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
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
});
