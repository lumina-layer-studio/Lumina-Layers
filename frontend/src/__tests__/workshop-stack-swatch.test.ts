import { afterEach, describe, expect, it, vi } from "vitest";

import type {
  StackResultReadResult,
  StackResultSnapshot,
  StackUniqueRecipeEntry,
  SwatchCardArtifact,
  SwatchCardHttpApi,
} from "../api/swatchCard";
import type { WorkshopRpcResponse } from "../workshop/contracts";
import { createWorkshopRpcHost } from "../workshop/runtime/rpcHost";
import { assertStackResultBinaryBudget } from "../workshop/runtime/payloadValidation";
import {
  createStackSwatchBridge,
  isCommittedSessionStatus,
  type ActiveConverterTarget,
  type CreateStackSwatchBridgeOptions,
  type StackSwatchSessionState,
} from "../workshop/stackSwatchBridge";

const ENTRY_ID = "e_0000000000000001";
const BACKEND_SNAPSHOT_ID = "snap_BACKENDID0000000000";

const LAYOUT = {
  columns: 8,
  swatchWidthMm: 12,
  swatchHeightMm: 12,
  gapMm: 1.6,
  marginMm: 3,
  spacerThickMm: null,
  includeOrientationNotch: true,
};

function request(
  method: string,
  payload: unknown,
  requestId = `request-${method}`,
): Record<string, unknown> {
  return {
    protocol: "lumina-workshop-rpc",
    version: 1,
    kind: "request",
    requestId,
    method,
    payload,
  };
}

function resultOf<T>(response: WorkshopRpcResponse): T {
  return response.result as T;
}

function makeEntry(
  overrides: Partial<StackUniqueRecipeEntry> = {},
): StackUniqueRecipeEntry {
  return {
    entryIndex: 0,
    entryId: ENTRY_ID,
    matchedHex: "#FF0000",
    matchedRgb: [255, 0, 0],
    cieLab: [53.24, 80.09, 67.2],
    cieLch: [53.24, 104.55, 40],
    layerStackTopToBottom: [0],
    effectiveLayerCount: 1,
    topFilamentSlotId: 0,
    dominantFilamentSlotId: 0,
    hasRegionOverride: false,
    hasVirtualMaterial: false,
    pixelCount: 100,
    areaRatio: 1,
    bboxPx: [0, 0, 9, 9],
    representativePixelPx: [5, 5],
    ...overrides,
  };
}

function makeSnapshot(
  overrides: Partial<StackResultSnapshot> = {},
): StackResultSnapshot {
  return {
    snapshotId: BACKEND_SNAPSHOT_ID,
    capturedAt: "2026-12-04T00:00:00Z",
    expiresAt: new Date(9_000_000).toISOString(),
    contentRevision: 7,
    sourceKind: "raster",
    colorMode: "five-color",
    materialSource: "lut",
    layerOrder: "Top2Bottom",
    maxLayerCount: 5,
    dynamicLayerCount: false,
    layerHeightMm: 0.2,
    spacerThickMm: 0.4,
    dimensions: {
      imageWidthPx: 10,
      imageHeightPx: 10,
      solidPixelCount: 100,
      physicalWidthMm: 20,
      physicalHeightMm: 20,
    },
    filaments: [
      {
        slotId: 0,
        role: "color",
        displayName: "Red",
        brand: null,
        hex: "#FF0000",
        rgb: [255, 0, 0],
        tdMm: null,
        isVirtual: false,
      },
    ],
    entries: [makeEntry()],
    previewImage: null,
    pixelMap: null,
    ...overrides,
  };
}

function makeArtifact(
  overrides: Partial<SwatchCardArtifact> = {},
): SwatchCardArtifact {
  return {
    fileId: "file-1",
    backendDownloadToken: "dl_backend0000000000001",
    fileName: "CARD-01.3mf",
    mimeType: "model/3mf",
    sizeBytes: 1024,
    expiresAt: new Date(1_000_000 + 3_600_000).toISOString(),
    cardIndex: 1,
    entryCount: 1,
    plateWidthMm: 100,
    plateHeightMm: 100,
    totalThicknessMm: 1.2,
    warnings: [],
    ...overrides,
  };
}

function cardPayload(
  snapshotId: string,
  entryIds: string[] = [ENTRY_ID],
): Record<string, unknown> {
  return {
    mode: "card",
    snapshotId,
    cardIndex: 1,
    totalCards: 1,
    cardTitle: "Card 1",
    entryIds,
    layout: LAYOUT,
    useActiveConverterTarget: true,
  };
}

function setup(
  apiOverrides: Partial<SwatchCardHttpApi> = {},
  initialTarget: ActiveConverterTarget | null = null,
  bridgeOverrides: Pick<
    CreateStackSwatchBridgeOptions,
    "createObjectUrl" | "revokeObjectUrl" | "download"
  > = {},
) {
  let now = 1_000_000;
  let session: StackSwatchSessionState = {
    sessionId: "session-1",
    contentCommitStatus: "committed",
    contentRevision: 7,
  };
  let activeTarget: ActiveConverterTarget | null = initialTarget;
  const download = bridgeOverrides.download ?? vi.fn().mockResolvedValue(undefined);
  const createObjectUrl =
    bridgeOverrides.createObjectUrl ??
    vi.fn((blob: Blob) => `blob:https://host.test/${blob.size}`);
  const revokeObjectUrl = bridgeOverrides.revokeObjectUrl ?? vi.fn();
  let tokenCounter = 0;
  const api: SwatchCardHttpApi = {
    readStackSnapshot: vi
      .fn()
      .mockResolvedValue({ available: true, snapshot: makeSnapshot() }),
    generateCard: vi.fn().mockResolvedValue(makeArtifact()),
    generateBundle: vi.fn().mockResolvedValue(
      makeArtifact({
        fileId: "file-bundle",
        backendDownloadToken: "dl_bundle0000000000001",
        fileName: "DECK.zip",
        mimeType: "application/zip",
        cardIndex: null,
      }),
    ),
    ...apiOverrides,
  };
  const bridge = createStackSwatchBridge({
    api,
    getSession: () => session,
    getActiveConverterTarget: () => activeTarget,
    now: () => now,
    createToken: (prefix) =>
      `${prefix}_${(tokenCounter += 1).toString(16).padStart(16, "0")}`,
    download,
    createObjectUrl,
    revokeObjectUrl,
  });
  const host = (
    moduleId = "fixture.stack",
    permissions: string[] = ["stack-result.read", "swatch-card.export"],
  ) =>
    createWorkshopRpcHost({
      identity: { moduleId, moduleVersion: "1.0.0" },
      permissions: new Set(permissions),
      handlers: bridge.handlers,
    });
  return {
    api,
    bridge,
    host,
    download,
    createObjectUrl,
    revokeObjectUrl,
    setSession(next: StackSwatchSessionState) {
      session = next;
    },
    setActiveTarget(next: ActiveConverterTarget | null) {
      activeTarget = next;
    },
    currentSession(): StackSwatchSessionState {
      return session;
    },
    advance(ms: number) {
      now += ms;
    },
    now() {
      return now;
    },
  };
}

/** Build an Axios-shaped rejection for the backend contract error paths. */
function httpFailure(detail: unknown): unknown {
  return { isAxiosError: true, response: { data: { detail } } };
}

afterEach(() => {
  vi.useRealTimers();
});

describe("Workshop stack-result and swatch-card bridge", () => {
  it("denies an undeclared stack-result permission before the handler runs", async () => {
    const ctx = setup();
    const response = await ctx.host("fixture.stack", []).dispatch(
      request("stackResult.read", {}),
    );
    expect(response).toMatchObject({
      ok: false,
      error: { code: "permission-denied" },
    });
    expect(ctx.api.readStackSnapshot).not.toHaveBeenCalled();
  });

  it("reports no active session without touching the converter API", async () => {
    const ctx = setup();
    ctx.setSession({ sessionId: null, contentCommitStatus: "idle" });
    const response = await ctx.host().dispatch(
      request("stackResult.read", {}),
    );
    expect(response).toMatchObject({
      ok: true,
      result: { available: false, reason: "no-active-session" },
    });
    expect(ctx.api.readStackSnapshot).not.toHaveBeenCalled();
  });

  it.each(["pending", "unknown", "failed"] as const)(
    "blocks a %s commit before the API is read",
    async (status) => {
      const ctx = setup();
      ctx.setSession({
        sessionId: "session-1",
        contentCommitStatus: status,
        contentRevision: 7,
      });
      const response = await ctx.host().dispatch(
        request("stackResult.read", {}),
      );
      expect(response).toMatchObject({
        ok: false,
        error: { code: "stack-result-uncommitted", retryable: true },
      });
      expect(ctx.api.readStackSnapshot).not.toHaveBeenCalled();
    },
  );

  it.each(["pending", "unknown", "failed"] as const)(
    "blocks %s card and bundle generation before the API is called",
    async (status) => {
      const ctx = setup();
      const read = await ctx.host().dispatch(
        request("stackResult.read", {}, "read"),
      );
      const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
        read,
      ).snapshot.snapshotId;
      ctx.setSession({
        sessionId: "session-1",
        contentCommitStatus: status,
        contentRevision: 7,
      });

      const card = await ctx.host().dispatch(
        request("swatchCard.generate", cardPayload(snapshotId), "card"),
      );
      expect(card).toMatchObject({
        ok: false,
        error: { code: "stack-result-uncommitted", retryable: true },
      });

      const bundle = await ctx.host().dispatch(
        request(
          "swatchCard.generate",
          {
            mode: "bundle",
            snapshotId,
            bundleTitle: "Deck",
            cardDownloadTokens: [
              "dl_backendcard000000001",
              "dl_backendcard000000002",
            ],
          },
          "bundle",
        ),
      );
      expect(bundle).toMatchObject({
        ok: false,
        error: { code: "stack-result-uncommitted", retryable: true },
      });
      expect(ctx.api.generateCard).not.toHaveBeenCalled();
      expect(ctx.api.generateBundle).not.toHaveBeenCalled();
    },
  );

  it("mints an opaque module-scoped snapshot token without leaking host details", async () => {
    const ctx = setup();
    const response = await ctx.host().dispatch(
      request("stackResult.read", {}),
    );
    expect(response.ok).toBe(true);
    const result = resultOf<{ available: true; snapshot: StackResultSnapshot }>(
      response,
    );
    expect(result.snapshot.snapshotId).toMatch(/^snap_[A-Za-z0-9_-]{16,64}$/);
    expect(result.snapshot.snapshotId).not.toBe(BACKEND_SNAPSHOT_ID);
    const serialized = JSON.stringify(result);
    expect(serialized).not.toContain("session-1");
    expect(serialized).not.toContain(BACKEND_SNAPSHOT_ID);
  });

  it("rejects a card that references an entry outside the snapshot", async () => {
    const ctx = setup();
    const read = await ctx.host().dispatch(
      request("stackResult.read", {}, "read"),
    );
    const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      read,
    ).snapshot.snapshotId;
    const response = await ctx.host().dispatch(
      request(
        "swatchCard.generate",
        cardPayload(snapshotId, ["e_ffffffffffffffff"]),
        "generate",
      ),
    );
    expect(response).toMatchObject({
      ok: false,
      error: { code: "swatch-card-entry-unknown" },
    });
    expect(ctx.api.generateCard).not.toHaveBeenCalled();
  });

  it("allows only one concurrent generation per module", async () => {
    let resolveCard: (artifact: SwatchCardArtifact) => void = () => undefined;
    const ctx = setup({
      generateCard: vi.fn(
        () =>
          new Promise<SwatchCardArtifact>((resolve) => {
            resolveCard = resolve;
          }),
      ),
    });
    const read = await ctx.host().dispatch(
      request("stackResult.read", {}, "read"),
    );
    const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      read,
    ).snapshot.snapshotId;

    const first = ctx.host().dispatch(
      request("swatchCard.generate", cardPayload(snapshotId), "first"),
    );
    await vi.waitFor(() =>
      expect(ctx.api.generateCard).toHaveBeenCalledTimes(1),
    );
    const second = await ctx.host().dispatch(
      request("swatchCard.generate", cardPayload(snapshotId), "second"),
    );
    expect(second).toMatchObject({
      ok: false,
      error: { code: "swatch-card-busy", retryable: true },
    });

    resolveCard(makeArtifact());
    await expect(first).resolves.toMatchObject({ ok: true });
  });

  it("isolates download tokens by module", async () => {
    const ctx = setup();
    const moduleA = ctx.host("module.a");
    const read = await moduleA.dispatch(
      request("stackResult.read", {}, "read"),
    );
    const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      read,
    ).snapshot.snapshotId;
    const generated = await moduleA.dispatch(
      request("swatchCard.generate", cardPayload(snapshotId), "generate"),
    );
    const downloadToken = resultOf<{ artifact: { downloadToken: string } }>(
      generated,
    ).artifact.downloadToken;

    const otherModule = await ctx.host("module.b").dispatch(
      request(
        "swatchCard.download",
        { downloadToken },
        "download",
      ),
    );
    expect(otherModule).toMatchObject({
      ok: false,
      error: { code: "swatch-card-download-expired" },
    });
    expect(ctx.download).not.toHaveBeenCalled();
  });

  it("triggers a trusted download for the owning module", async () => {
    const ctx = setup();
    const moduleHost = ctx.host("module.a");
    const read = await moduleHost.dispatch(
      request("stackResult.read", {}, "read"),
    );
    const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      read,
    ).snapshot.snapshotId;
    const generated = await moduleHost.dispatch(
      request("swatchCard.generate", cardPayload(snapshotId), "generate"),
    );
    const downloadToken = resultOf<{ artifact: { downloadToken: string } }>(
      generated,
    ).artifact.downloadToken;

    const response = await moduleHost.dispatch(
      request("swatchCard.download", { downloadToken }, "download"),
    );

    expect(response).toMatchObject({
      ok: true,
      result: {
        status: "triggered",
        fileName: "CARD-01.3mf",
        mimeType: "model/3mf",
        sizeBytes: 1024,
      },
    });
    expect(ctx.download).toHaveBeenCalledWith(
      expect.stringContaining("/api/files/file-1"),
      "CARD-01.3mf",
      expect.any(AbortSignal),
    );
  });

  it("forwards the optional layout fields for card generation", async () => {
    const ctx = setup();
    const read = await ctx.host().dispatch(
      request("stackResult.read", {}, "read"),
    );
    const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      read,
    ).snapshot.snapshotId;

    await ctx.host().dispatch(
      request(
        "swatchCard.generate",
        {
          ...cardPayload(snapshotId),
          layout: {
            ...LAYOUT,
            separateBacking: true,
            enableCoating: true,
            coatingHeightMm: 0.06,
          },
        },
        "generate-layout",
      ),
    );

    expect(ctx.api.generateCard).toHaveBeenCalledWith(
      "session-1",
      BACKEND_SNAPSHOT_ID,
      expect.objectContaining({
        layout: {
          ...LAYOUT,
          separateBacking: true,
          enableCoating: true,
          coatingHeightMm: 0.06,
        },
      }),
      expect.any(AbortSignal),
    );
  });

  it("triggers a trusted top-level blob download for a client buffer", async () => {
    const ctx = setup();
    const content = new Uint8Array([60, 104, 116, 109, 108, 62]).buffer;

    const response = await ctx.host().dispatch(
      request(
        "swatchCard.download",
        {
          fileName: "CARD-01.html",
          mimeType: "text/html;charset=utf-8",
          content,
        },
        "download-buffer",
      ),
    );

    expect(response).toMatchObject({
      ok: true,
      result: {
        status: "triggered",
        fileName: "CARD-01.html",
        mimeType: "text/html;charset=utf-8",
        sizeBytes: 6,
      },
    });
    expect(ctx.createObjectUrl).toHaveBeenCalledTimes(1);
    const blob = (
      ctx.createObjectUrl as unknown as { mock: { calls: Array<[Blob]> } }
    ).mock.calls[0][0];
    expect(blob.size).toBe(6);
    expect(blob.type).toBe("text/html;charset=utf-8");
    expect(ctx.download).toHaveBeenCalledWith(
      "blob:https://host.test/6",
      "CARD-01.html",
      expect.any(AbortSignal),
    );
    expect(JSON.stringify(response)).not.toContain("60,104");
  });

  it("revokes client blob URLs after 60 seconds and on dispose", async () => {
    vi.useFakeTimers();
    const ctx = setup();
    const payload = {
      fileName: "CARD-01.png",
      mimeType: "image/png",
      content: new Uint8Array([137, 80, 78, 71]).buffer,
    };

    const first = await ctx.host().dispatch(
      request("swatchCard.download", payload, "download-png"),
    );
    expect(first).toMatchObject({ ok: true });
    expect(ctx.revokeObjectUrl).not.toHaveBeenCalled();

    vi.advanceTimersByTime(59_999);
    expect(ctx.revokeObjectUrl).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(ctx.revokeObjectUrl).toHaveBeenCalledTimes(1);
    expect(ctx.revokeObjectUrl).toHaveBeenCalledWith(
      "blob:https://host.test/4",
    );

    const second = await ctx.host().dispatch(
      request(
        "swatchCard.download",
        { ...payload, fileName: "CARD-02.svg", mimeType: "image/svg+xml" },
        "download-svg",
      ),
    );
    expect(second).toMatchObject({ ok: true });
    ctx.bridge.dispose();
    expect(ctx.revokeObjectUrl).toHaveBeenCalledTimes(2);
    vi.advanceTimersByTime(60_000);
    expect(ctx.revokeObjectUrl).toHaveBeenCalledTimes(2);
  });

  it("rejects an expired download token", async () => {
    const ctx = setup({
      generateCard: vi.fn().mockResolvedValue(
        makeArtifact({
          expiresAt: new Date(1_000_000 + 1_000).toISOString(),
        }),
      ),
    });
    const moduleHost = ctx.host("module.a");
    const read = await moduleHost.dispatch(
      request("stackResult.read", {}, "read"),
    );
    const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      read,
    ).snapshot.snapshotId;
    const generated = await moduleHost.dispatch(
      request("swatchCard.generate", cardPayload(snapshotId), "generate"),
    );
    const downloadToken = resultOf<{ artifact: { downloadToken: string } }>(
      generated,
    ).artifact.downloadToken;

    ctx.advance(2_000);
    const response = await moduleHost.dispatch(
      request("swatchCard.download", { downloadToken }, "download"),
    );
    expect(response).toMatchObject({
      ok: false,
      error: { code: "swatch-card-download-expired" },
    });
    expect(ctx.download).not.toHaveBeenCalled();
  });

  it("reports an expired snapshot as stack-snapshot-expired", async () => {
    const ctx = setup();
    const read = await ctx.host().dispatch(
      request("stackResult.read", {}, "read"),
    );
    const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      read,
    ).snapshot.snapshotId;

    // makeSnapshot expires at 9_000_000 ms; the clock starts at 1_000_000.
    ctx.advance(8_000_000);
    const response = await ctx.host().dispatch(
      request("swatchCard.generate", cardPayload(snapshotId), "generate"),
    );
    expect(response).toMatchObject({
      ok: false,
      error: { code: "stack-snapshot-expired", retryable: true },
    });
    expect(ctx.api.generateCard).not.toHaveBeenCalled();
  });

  it("marks a snapshot stale when the converter content revision changes", async () => {
    const ctx = setup();
    const read = await ctx.host().dispatch(
      request("stackResult.read", {}, "read"),
    );
    const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      read,
    ).snapshot.snapshotId;

    ctx.setSession({
      sessionId: "session-1",
      contentCommitStatus: "committed",
      contentRevision: 8,
    });
    const response = await ctx.host().dispatch(
      request("swatchCard.generate", cardPayload(snapshotId), "generate"),
    );
    expect(response).toMatchObject({
      ok: false,
      error: { code: "stack-snapshot-stale", retryable: true },
    });
    expect(ctx.api.generateCard).not.toHaveBeenCalled();
  });

  it("packs a bundle from previously generated card tokens", async () => {
    const ctx = setup({
      generateCard: vi
        .fn()
        .mockResolvedValueOnce(
          makeArtifact({
            fileId: "file-1",
            backendDownloadToken: "dl_backendcard000000001",
            fileName: "CARD-01.3mf",
          }),
        )
        .mockResolvedValueOnce(
          makeArtifact({
            fileId: "file-2",
            backendDownloadToken: "dl_backendcard000000002",
            fileName: "CARD-02.3mf",
          }),
        ),
    });
    const moduleHost = ctx.host("module.a");
    const read = await moduleHost.dispatch(
      request("stackResult.read", {}, "read"),
    );
    const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      read,
    ).snapshot.snapshotId;

    const first = await moduleHost.dispatch(
      request("swatchCard.generate", cardPayload(snapshotId), "card-1"),
    );
    const second = await moduleHost.dispatch(
      request("swatchCard.generate", cardPayload(snapshotId), "card-2"),
    );
    const tokenOf = (response: WorkshopRpcResponse) =>
      resultOf<{ artifact: { downloadToken: string } }>(response).artifact
        .downloadToken;

    const bundle = await moduleHost.dispatch(
      request(
        "swatchCard.generate",
        {
          mode: "bundle",
          snapshotId,
          bundleTitle: "Deck",
          cardDownloadTokens: [tokenOf(first), tokenOf(second)],
        },
        "bundle",
      ),
    );

    expect(bundle).toMatchObject({
      ok: true,
      result: {
        kind: "bundle",
        artifact: {
          fileName: "DECK.zip",
          mimeType: "application/zip",
        },
      },
    });
    // The bundle must translate host-minted module tokens back to the
    // backend download handles and never send raw file IDs.
    expect(ctx.api.generateBundle).toHaveBeenCalledWith(
      "session-1",
      BACKEND_SNAPSHOT_ID,
      {
        bundleTitle: "Deck",
        cardDownloadTokens: [
          "dl_backendcard000000001",
          "dl_backendcard000000002",
        ],
      },
      expect.any(AbortSignal),
    );
  });

  it("forwards the full seven-field active converter target for card generation", async () => {
    const target: ActiveConverterTarget = {
      printerId: "bambu-x1c",
      slicer: "OrcaSlicer",
      nozzleSize: "0.6",
      deviceProfileId: "OrcaSlicer:bbl:bambu-lab-x1c:0.6",
      buildPlateId: "Textured PEI Plate",
      custom3mfTemplateId: "tpl-abc",
      enableWipeTowerAutoPlacement: false,
    };
    const ctx = setup({}, target);
    const read = await ctx.host().dispatch(
      request("stackResult.read", {}, "read"),
    );
    const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      read,
    ).snapshot.snapshotId;

    await ctx.host().dispatch(
      request("swatchCard.generate", cardPayload(snapshotId), "generate"),
    );

    expect(ctx.api.generateCard).toHaveBeenCalledWith(
      "session-1",
      BACKEND_SNAPSHOT_ID,
      expect.objectContaining({
        useActiveConverterTarget: true,
        printerId: "bambu-x1c",
        slicer: "OrcaSlicer",
        nozzleSize: "0.6",
        deviceProfileId: "OrcaSlicer:bbl:bambu-lab-x1c:0.6",
        buildPlateId: "Textured PEI Plate",
        custom3mfTemplateId: "tpl-abc",
        enableWipeTowerAutoPlacement: false,
      }),
      expect.any(AbortSignal),
    );
  });

  it("passes explicit null target fields through instead of dropping them", async () => {
    const ctx = setup(
      {},
      {
        printerId: "bambu-x1c",
        slicer: "OrcaSlicer",
        nozzleSize: "0.6",
        deviceProfileId: null,
        buildPlateId: null,
        custom3mfTemplateId: null,
        enableWipeTowerAutoPlacement: false,
      },
    );
    const read = await ctx.host().dispatch(
      request("stackResult.read", {}, "read"),
    );
    const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      read,
    ).snapshot.snapshotId;

    await ctx.host().dispatch(
      request("swatchCard.generate", cardPayload(snapshotId), "generate"),
    );

    expect(ctx.api.generateCard).toHaveBeenCalledWith(
      "session-1",
      BACKEND_SNAPSHOT_ID,
      expect.objectContaining({
        custom3mfTemplateId: null,
        enableWipeTowerAutoPlacement: false,
      }),
      expect.any(AbortSignal),
    );
  });

  it.each([
    ["", "textured-pei-plate"],
    ["   ", "smooth-pei-plate"],
  ])(
    "drops a dangling build plate when the device profile is %j",
    async (deviceProfileId, buildPlateId) => {
      const ctx = setup({}, {
        printerId: "bambu-h2d",
        slicer: "OrcaSlicer",
        nozzleSize: "0.4",
        deviceProfileId,
        buildPlateId,
      });
      const read = await ctx.host().dispatch(
        request("stackResult.read", {}, "read"),
      );
      const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
        read,
      ).snapshot.snapshotId;

      await ctx.host().dispatch(
        request("swatchCard.generate", cardPayload(snapshotId), "generate"),
      );

      expect(ctx.api.generateCard).toHaveBeenCalledWith(
        "session-1",
        BACKEND_SNAPSHOT_ID,
        expect.objectContaining({
          printerId: "bambu-h2d",
          slicer: "OrcaSlicer",
          nozzleSize: "0.4",
          deviceProfileId: null,
          buildPlateId: null,
        }),
        expect.any(AbortSignal),
      );
    },
  );

  it("omits the active converter target when the module opts out", async () => {
    const ctx = setup(
      {},
      { printerId: "bambu-x1c", slicer: "OrcaSlicer", nozzleSize: "0.6" },
    );
    const read = await ctx.host().dispatch(
      request("stackResult.read", {}, "read"),
    );
    const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      read,
    ).snapshot.snapshotId;

    await ctx.host().dispatch(
      request(
        "swatchCard.generate",
        { ...cardPayload(snapshotId), useActiveConverterTarget: false },
        "generate",
      ),
    );

    const call = (
      ctx.api.generateCard as unknown as {
        mock: { calls: Array<[string, string, Record<string, unknown>]> };
      }
    ).mock.calls[0];
    expect(call[2]).toMatchObject({ useActiveConverterTarget: false });
    expect(call[2]).not.toHaveProperty("printerId");
    expect(call[2]).not.toHaveProperty("slicer");
    expect(call[2]).not.toHaveProperty("nozzleSize");
    expect(call[2]).not.toHaveProperty("deviceProfileId");
    expect(call[2]).not.toHaveProperty("buildPlateId");
    expect(call[2]).not.toHaveProperty("custom3mfTemplateId");
    expect(call[2]).not.toHaveProperty("enableWipeTowerAutoPlacement");
  });

  it("passes through whitelisted backend contract error codes", async () => {
    const ctx = setup({
      readStackSnapshot: vi
        .fn()
        .mockRejectedValue(
          httpFailure({
            code: "stack-snapshot-stale",
            message: "revision drifted",
            recoverable: true,
          }),
        ),
      generateCard: vi
        .fn()
        .mockRejectedValue(
          httpFailure({
            code: "swatch-card-capacity-exceeded",
            message: "too many colors",
            recoverable: false,
          }),
        ),
      generateBundle: vi
        .fn()
        .mockRejectedValue(
          httpFailure({
            code: "swatch-card-download-expired",
            message: "token expired",
            recoverable: true,
          }),
        ),
    });
    const moduleHost = ctx.host("module.a");

    const read = await moduleHost.dispatch(
      request("stackResult.read", {}, "read"),
    );
    expect(read).toMatchObject({
      ok: false,
      error: { code: "stack-snapshot-stale", retryable: true },
    });

    // A stale read never mints a snapshot, so drive generation from a second
    // bridge whose read succeeds but whose generation fails.
    const generateCtx = setup({
      generateCard: vi
        .fn()
        .mockRejectedValue(
          httpFailure({
            code: "swatch-card-capacity-exceeded",
            message: "too many colors",
            recoverable: false,
          }),
        ),
    });
    const generateHost = generateCtx.host("module.a");
    const okRead = await generateHost.dispatch(
      request("stackResult.read", {}, "read"),
    );
    const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      okRead,
    ).snapshot.snapshotId;
    const card = await generateHost.dispatch(
      request("swatchCard.generate", cardPayload(snapshotId), "generate"),
    );
    expect(card).toMatchObject({
      ok: false,
      error: { code: "swatch-card-capacity-exceeded", retryable: false },
    });

    const bundleCtx = setup({
      generateCard: vi
        .fn()
        .mockResolvedValueOnce(
          makeArtifact({
            backendDownloadToken: "dl_backendcard000000001",
          }),
        )
        .mockResolvedValueOnce(
          makeArtifact({
            backendDownloadToken: "dl_backendcard000000002",
          }),
        ),
      generateBundle: vi
        .fn()
        .mockRejectedValue(
          httpFailure({
            code: "swatch-card-download-expired",
            message: "token expired",
            recoverable: true,
          }),
        ),
    });
    const bundleHost = bundleCtx.host("module.a");
    const bundleRead = await bundleHost.dispatch(
      request("stackResult.read", {}, "read"),
    );
    const bundleSnapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      bundleRead,
    ).snapshot.snapshotId;
    const first = await bundleHost.dispatch(
      request("swatchCard.generate", cardPayload(bundleSnapshotId), "card-1"),
    );
    const second = await bundleHost.dispatch(
      request("swatchCard.generate", cardPayload(bundleSnapshotId), "card-2"),
    );
    const tokenOf = (response: WorkshopRpcResponse) =>
      resultOf<{ artifact: { downloadToken: string } }>(response).artifact
        .downloadToken;
    const bundle = await bundleHost.dispatch(
      request(
        "swatchCard.generate",
        {
          mode: "bundle",
          snapshotId: bundleSnapshotId,
          bundleTitle: "Deck",
          cardDownloadTokens: [tokenOf(first), tokenOf(second)],
        },
        "bundle",
      ),
    );
    expect(bundle).toMatchObject({
      ok: false,
      error: { code: "swatch-card-download-expired", retryable: true },
    });
  });

  it("maps a list-shaped 422 to rpc-payload-invalid", async () => {
    const ctx = setup({
      generateCard: vi.fn().mockRejectedValue(
        httpFailure([{ loc: ["body", "cardIndex"], msg: "bad", type: "int" }]),
      ),
    });
    const read = await ctx.host().dispatch(
      request("stackResult.read", {}, "read"),
    );
    const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      read,
    ).snapshot.snapshotId;
    const response = await ctx.host().dispatch(
      request("swatchCard.generate", cardPayload(snapshotId), "generate"),
    );
    expect(response).toMatchObject({
      ok: false,
      error: { code: "rpc-payload-invalid", retryable: false },
    });
  });

  it("degrades unknown backend codes to the sanitized fallback", async () => {
    const ctx = setup({
      generateCard: vi.fn().mockRejectedValue(
        httpFailure({
          code: "swatch-card-input-invalid",
          message: "C:\\secret\\path.py line 42",
          recoverable: false,
        }),
      ),
    });
    const read = await ctx.host().dispatch(
      request("stackResult.read", {}, "read"),
    );
    const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      read,
    ).snapshot.snapshotId;
    const response = await ctx.host().dispatch(
      request("swatchCard.generate", cardPayload(snapshotId), "generate"),
    );
    expect(response).toMatchObject({
      ok: false,
      error: { code: "swatch-card-export-failed", retryable: true },
    });
    expect(JSON.stringify(response)).not.toContain("secret");
  });

  it("rejects card and bundle payloads outside the 1..256 closed contract", async () => {
    const ctx = setup();
    const read = await ctx.host().dispatch(
      request("stackResult.read", {}, "read"),
    );
    const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      read,
    ).snapshot.snapshotId;
    const tooManyEntries = Array.from(
      { length: 257 },
      (_, index) => `e_${index.toString(16).padStart(16, "0")}`,
    );

    const oversized = await ctx.host().dispatch(
      request(
        "swatchCard.generate",
        cardPayload(snapshotId, tooManyEntries),
        "oversized",
      ),
    );
    expect(oversized).toMatchObject({
      ok: false,
      error: { code: "rpc-payload-invalid" },
    });

    const tinyBundle = await ctx.host().dispatch(
      request(
        "swatchCard.generate",
        {
          mode: "bundle",
          snapshotId,
          bundleTitle: "Deck",
          cardDownloadTokens: ["dl_0000000000000001"],
        },
        "tiny-bundle",
      ),
    );
    expect(tinyBundle).toMatchObject({
      ok: false,
      error: { code: "rpc-payload-invalid" },
    });
  });

  it("classifies only idle and committed sessions as readable", () => {
    expect(isCommittedSessionStatus("idle")).toBe(true);
    expect(isCommittedSessionStatus("committed")).toBe(true);
    expect(isCommittedSessionStatus("pending")).toBe(false);
    expect(isCommittedSessionStatus("unknown")).toBe(false);
    expect(isCommittedSessionStatus("failed")).toBe(false);
  });

  it("rejects every handler after dispose and reopens after activate", async () => {
    const ctx = setup();
    ctx.bridge.dispose();

    const closedRead = await ctx.host().dispatch(
      request("stackResult.read", {}, "read-after-dispose"),
    );
    expect(closedRead).toMatchObject({
      ok: false,
      error: { code: "stack-result-unavailable" },
    });
    expect(ctx.api.readStackSnapshot).not.toHaveBeenCalled();

    const closedDownload = await ctx.host().dispatch(
      request(
        "swatchCard.download",
        { downloadToken: "dl_0000000000000001" },
        "download-after-dispose",
      ),
    );
    expect(closedDownload).toMatchObject({
      ok: false,
      error: { code: "swatch-card-download-expired" },
    });

    ctx.bridge.activate();
    const reopened = await ctx.host().dispatch(
      request("stackResult.read", {}, "read-after-activate"),
    );
    expect(reopened.ok).toBe(true);
    expect(resultOf<{ available: boolean }>(reopened).available).toBe(true);
    expect(ctx.api.readStackSnapshot).toHaveBeenCalledTimes(1);
  });

  it("does not revive tokens cleared by dispose when the bridge is reactivated", async () => {
    const ctx = setup();
    const read = await ctx.host().dispatch(
      request("stackResult.read", {}, "read-before-dispose"),
    );
    const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      read,
    ).snapshot.snapshotId;
    expect(snapshotId).toMatch(/^snap_/);

    ctx.bridge.dispose();
    ctx.bridge.activate();

    const staleGenerate = await ctx.host().dispatch(
      request(
        "swatchCard.generate",
        cardPayload(snapshotId),
        "generate-stale-snapshot",
      ),
    );
    expect(staleGenerate).toMatchObject({
      ok: false,
      error: { code: "stack-result-unavailable" },
    });
    expect(ctx.api.generateCard).not.toHaveBeenCalled();

    // A fresh read mints a new token and works again.
    const reread = await ctx.host().dispatch(
      request("stackResult.read", {}, "read-after-reactivate"),
    );
    const freshSnapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      reread,
    ).snapshot.snapshotId;
    expect(freshSnapshotId).not.toBe(snapshotId);
    const generate = await ctx.host().dispatch(
      request(
        "swatchCard.generate",
        cardPayload(freshSnapshotId),
        "generate-fresh-snapshot",
      ),
    );
    expect(generate.ok).toBe(true);
    expect(ctx.api.generateCard).toHaveBeenCalledTimes(1);
  });

  it("discards an in-flight stack read that completes after dispose and activate", async () => {
    const readCall: {
      resolve: ((value: StackResultReadResult) => void) | null;
      signal: AbortSignal | null;
    } = { resolve: null, signal: null };
    const ctx = setup({
      readStackSnapshot: vi.fn(
        (_sessionId: string, _options: unknown, signal: AbortSignal) =>
          new Promise<StackResultReadResult>((resolve) => {
            readCall.resolve = resolve;
            readCall.signal = signal;
          }),
      ),
    });

    const pendingRead = ctx.host().dispatch(
      request("stackResult.read", {}, "read-in-flight"),
    );
    await vi.waitFor(() =>
      expect(ctx.api.readStackSnapshot).toHaveBeenCalledTimes(1),
    );
    expect(readCall.signal?.aborted).toBe(false);

    ctx.bridge.dispose();
    ctx.bridge.activate();
    expect(readCall.signal?.aborted).toBe(true);

    readCall.resolve?.({ available: true, snapshot: makeSnapshot() });
    await expect(pendingRead).resolves.toMatchObject({
      ok: false,
      error: { code: "stack-result-unavailable" },
    });
  });

  it("keeps a newer generation's lock when a stale generation completes", async () => {
    const calls: Array<{
      resolve: (artifact: SwatchCardArtifact) => void;
      signal: AbortSignal;
    }> = [];
    const ctx = setup({
      generateCard: vi.fn(
        (
          _sessionId: string,
          _snapshotId: string,
          _request: unknown,
          signal: AbortSignal,
        ) =>
          new Promise<SwatchCardArtifact>((resolve) => {
            calls.push({ resolve, signal });
          }),
      ),
    });

    const firstRead = await ctx.host().dispatch(
      request("stackResult.read", {}, "read-first"),
    );
    const firstSnapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      firstRead,
    ).snapshot.snapshotId;
    const staleGenerate = ctx.host().dispatch(
      request(
        "swatchCard.generate",
        cardPayload(firstSnapshotId),
        "generate-stale",
      ),
    );
    await vi.waitFor(() => expect(ctx.api.generateCard).toHaveBeenCalledTimes(1));
    expect(calls[0].signal.aborted).toBe(false);

    ctx.bridge.dispose();
    ctx.bridge.activate();
    expect(calls[0].signal.aborted).toBe(true);

    const secondRead = await ctx.host().dispatch(
      request("stackResult.read", {}, "read-second"),
    );
    const secondSnapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      secondRead,
    ).snapshot.snapshotId;
    const freshGenerate = ctx.host().dispatch(
      request(
        "swatchCard.generate",
        cardPayload(secondSnapshotId),
        "generate-fresh",
      ),
    );
    await vi.waitFor(() => expect(ctx.api.generateCard).toHaveBeenCalledTimes(2));

    // The stale completion must fail without releasing the fresh lock.
    calls[0].resolve(makeArtifact());
    await expect(staleGenerate).resolves.toMatchObject({
      ok: false,
      error: { code: "swatch-card-export-failed" },
    });

    const competing = await ctx.host().dispatch(
      request(
        "swatchCard.generate",
        cardPayload(secondSnapshotId),
        "generate-competing",
      ),
    );
    expect(competing).toMatchObject({
      ok: false,
      error: { code: "swatch-card-busy", retryable: true },
    });

    calls[1].resolve(makeArtifact());
    await expect(freshGenerate).resolves.toMatchObject({ ok: true });
  });

  it("drops in-flight downloads that complete after dispose and activate", async () => {
    const downloadCalls: Array<{ resolve: () => void; signal?: AbortSignal }> =
      [];
    const download = vi.fn(
      (_url: string, _fileName: string, signal?: AbortSignal) =>
        new Promise<void>((resolve) => {
          downloadCalls.push({ resolve, signal });
        }),
    );
    const ctx = setup({}, null, { download });
    const read = await ctx.host().dispatch(
      request("stackResult.read", {}, "read"),
    );
    const snapshotId = resultOf<{ snapshot: StackResultSnapshot }>(
      read,
    ).snapshot.snapshotId;
    const generated = await ctx.host().dispatch(
      request("swatchCard.generate", cardPayload(snapshotId), "generate"),
    );
    const downloadToken = resultOf<{ artifact: { downloadToken: string } }>(
      generated,
    ).artifact.downloadToken;

    const pendingTokenDownload = ctx.host().dispatch(
      request("swatchCard.download", { downloadToken }, "download-token"),
    );
    await vi.waitFor(() => expect(download).toHaveBeenCalledTimes(1));
    ctx.bridge.dispose();
    ctx.bridge.activate();
    expect(downloadCalls[0].signal?.aborted).toBe(true);
    downloadCalls[0].resolve();
    await expect(pendingTokenDownload).resolves.toMatchObject({
      ok: false,
      error: { code: "swatch-card-download-expired" },
    });

    // A client-buffer lease created before dispose is revoked, and a late
    // completion must not revoke it twice.
    const pendingBufferDownload = ctx.host().dispatch(
      request(
        "swatchCard.download",
        {
          fileName: "card.html",
          mimeType: "text/html;charset=utf-8",
          content: new ArrayBuffer(4),
        },
        "download-buffer",
      ),
    );
    await vi.waitFor(() => expect(download).toHaveBeenCalledTimes(2));
    ctx.bridge.dispose();
    ctx.bridge.activate();
    expect(downloadCalls[1].signal?.aborted).toBe(true);
    expect(ctx.revokeObjectUrl).toHaveBeenCalledTimes(1);
    downloadCalls[1].resolve();
    await expect(pendingBufferDownload).resolves.toMatchObject({
      ok: false,
      error: { code: "swatch-card-download-expired" },
    });
    expect(ctx.revokeObjectUrl).toHaveBeenCalledTimes(1);
  });

  it("enforces the aggregate 64 MiB snapshot binary budget", () => {
    expect(() =>
      assertStackResultBinaryBudget(
        { previewImage: { pngBytes: new ArrayBuffer(8) } },
        4,
      ),
    ).toThrowError(
      expect.objectContaining({ code: "rpc-binary-too-large" }),
    );
    expect(() =>
      assertStackResultBinaryBudget(
        {
          previewImage: { pngBytes: new ArrayBuffer(4) },
          pixelMap: { indexBuffer: new ArrayBuffer(4) },
        },
        8,
      ),
    ).not.toThrow();
  });
});
