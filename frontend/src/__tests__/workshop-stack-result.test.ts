import { afterEach, describe, expect, it, vi } from "vitest";

import type {
  StackResultHttpApi,
  StackResultReadResult,
  StackResultSnapshot,
  StackUniqueRecipeEntry,
} from "../api/stackResult";
import type { WorkshopRpcResponse } from "../workshop/contracts";
import { createWorkshopRpcHost } from "../workshop/runtime/rpcHost";
import { assertStackResultBinaryBudget } from "../workshop/runtime/payloadValidation";
import {
  createStackResultBridge,
  isCommittedSessionStatus,
  triggerTrustedBlobDownload,
  type CreateStackResultBridgeOptions,
  type StackResultLiveHints,
  type StackResultSessionState,
  type TrustedDownloadHost,
} from "../workshop/stackResultBridge";

const ENTRY_ID = "e_0000000000000001";
const BACKEND_SNAPSHOT_ID = "snap_BACKENDID0000000000";
const ALL_PERMISSIONS = ["stack-result.read", "file.download"];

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
    matchedHex: "#ff0000",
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
    capturedAt: "2026-12-12T00:00:00Z",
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
        hex: "#ff0000",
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

const DEFAULT_HINTS: StackResultLiveHints = {
  coating: { enableCoating: true, modelSurfaceEnabled: false, heightMm: 0.08 },
  nozzleSize: { raw: "0.4" },
};

function setup(
  apiOverrides: Partial<StackResultHttpApi> = {},
  bridgeOverrides: Partial<CreateStackResultBridgeOptions> = {},
) {
  let session: StackResultSessionState = {
    sessionId: "session-1",
    contentCommitStatus: "committed",
    contentRevision: 7,
  };
  let hints: StackResultLiveHints | null = DEFAULT_HINTS;
  const triggerDownload =
    bridgeOverrides.triggerDownload ??
    (bridgeOverrides.downloadHost === undefined
      ? vi.fn().mockResolvedValue(undefined)
      : undefined);
  const createObjectUrl =
    bridgeOverrides.createObjectUrl ??
    vi.fn((blob: Blob) => `blob:https://host.test/${blob.size}`);
  const revokeObjectUrl = bridgeOverrides.revokeObjectUrl ?? vi.fn();
  let tokenCounter = 0;
  const api: StackResultHttpApi = {
    readStackSnapshot: vi
      .fn()
      .mockResolvedValue({ available: true, snapshot: makeSnapshot() }),
    ...apiOverrides,
  };
  const bridge = createStackResultBridge({
    api,
    getSession: () => session,
    getLiveHints: () => hints,
    createToken: (prefix) =>
      `${prefix}_${(tokenCounter += 1).toString(16).padStart(16, "0")}`,
    ...(triggerDownload === undefined ? {} : { triggerDownload }),
    createObjectUrl,
    revokeObjectUrl,
    ...bridgeOverrides,
  });
  const host = (
    moduleId = "fixture.stack",
    permissions: string[] = ALL_PERMISSIONS,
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
    triggerDownload,
    createObjectUrl,
    revokeObjectUrl,
    setSession(next: StackResultSessionState) {
      session = next;
    },
    setHints(next: StackResultLiveHints | null) {
      hints = next;
    },
  };
}

function downloadPayload(
  overrides: Record<string, unknown> = {},
): Record<string, unknown> {
  return {
    fileName: "REPORT-01.html",
    mimeType: "text/html;charset=utf-8",
    content: new Uint8Array([60, 104, 116, 109, 108, 62]).buffer,
    ...overrides,
  };
}

function fakeDownloadHost() {
  const anchor = {
    href: "",
    download: "",
    rel: "",
    style: {} as CSSStyleDeclaration,
    click: vi.fn(),
    remove: vi.fn(),
  };
  const hostDocument = {
    createElement: vi.fn(() => anchor),
    body: { appendChild: vi.fn() },
  };
  const sandboxDocument = {
    createElement: vi.fn(),
    body: { appendChild: vi.fn() },
  };
  return {
    anchor,
    hostDocument,
    sandboxDocument,
    host: {
      document: hostDocument,
      window: { document: hostDocument },
    } as unknown as TrustedDownloadHost,
    sandboxHost: {
      document: sandboxDocument,
      window: { document: sandboxDocument },
    } as unknown as TrustedDownloadHost,
  };
}

afterEach(() => {
  vi.useRealTimers();
});

describe("Workshop stack-result bridge", () => {
  it("denies an undeclared permission before the handler runs", async () => {
    const ctx = setup();
    const denied = await ctx.host("fixture.stack", []).dispatch(
      request("stackResult.read", {}),
    );
    expect(denied).toMatchObject({
      ok: false,
      error: { code: "permission-denied" },
    });
    const deniedDownload = await ctx.host("fixture.stack", []).dispatch(
      request("file.download", downloadPayload()),
    );
    expect(deniedDownload).toMatchObject({
      ok: false,
      error: { code: "permission-denied" },
    });
    expect(ctx.api.readStackSnapshot).not.toHaveBeenCalled();
    expect(ctx.createObjectUrl).not.toHaveBeenCalled();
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

  it("mints an opaque snapshot token and normalizes hex colors", async () => {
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
    expect(result.snapshot.entries[0].matchedHex).toBe("#FF0000");
    expect(result.snapshot.filaments[0].hex).toBe("#FF0000");
    const serialized = JSON.stringify(result);
    expect(serialized).not.toContain("session-1");
    expect(serialized).not.toContain(BACKEND_SNAPSHOT_ID);
  });

  it("injects the live coating and nozzle hints into a copy", async () => {
    const ctx = setup();
    const response = await ctx.host().dispatch(
      request("stackResult.read", {}),
    );
    const snapshot = resultOf<{ snapshot: StackResultSnapshot }>(
      response,
    ).snapshot;
    expect(snapshot.enableCoating).toBe(true);
    expect(snapshot.coatingHeightMm).toBe(0.08);
    expect(snapshot.activeNozzleSizeMm).toBe(0.4);
    expect(snapshot.contentRevision).toBe(7);
  });

  it("reports a disabled coating as enableCoating false with a null height", async () => {
    const ctx = setup();
    ctx.setHints({
      coating: { enableCoating: false, modelSurfaceEnabled: false, heightMm: 0.08 },
      nozzleSize: { raw: "0.4" },
    });
    const response = await ctx.host().dispatch(
      request("stackResult.read", {}),
    );
    const snapshot = resultOf<{ snapshot: StackResultSnapshot }>(
      response,
    ).snapshot;
    expect(snapshot.enableCoating).toBe(false);
    expect(snapshot.coatingHeightMm).toBeNull();
  });

  it("disables coating when model surface mode owns the surface", async () => {
    const ctx = setup();
    ctx.setHints({
      coating: { enableCoating: true, modelSurfaceEnabled: true, heightMm: 0.08 },
      nozzleSize: { raw: "0.4" },
    });
    const response = await ctx.host().dispatch(
      request("stackResult.read", {}),
    );
    const snapshot = resultOf<{ snapshot: StackResultSnapshot }>(
      response,
    ).snapshot;
    expect(snapshot.enableCoating).toBe(false);
    expect(snapshot.coatingHeightMm).toBeNull();
  });

  it.each([
    ["below range", 0.03, null],
    ["above range", 0.13, null],
    ["boundary low", 0.04, 0.04],
    ["boundary high", 0.12, 0.12],
    ["not a number", Number.NaN, null],
    ["a string", "0.08", null],
    ["missing", undefined, null],
  ] as const)(
    "normalizes a coating height that is %s",
    async (_label, heightMm, expected) => {
      const ctx = setup();
      ctx.setHints({
        coating: { enableCoating: true, modelSurfaceEnabled: false, heightMm },
        nozzleSize: { raw: "0.4" },
      });
      const response = await ctx.host().dispatch(
        request("stackResult.read", {}),
      );
      const snapshot = resultOf<{ snapshot: StackResultSnapshot }>(
        response,
      ).snapshot;
      expect(snapshot.enableCoating).toBe(true);
      expect(snapshot.coatingHeightMm).toBe(expected);
    },
  );

  it("omits both coating hints when the toggle state is unavailable", async () => {
    const ctx = setup();
    ctx.setHints({ coating: null, nozzleSize: { raw: "0.4" } });
    const response = await ctx.host().dispatch(
      request("stackResult.read", {}),
    );
    const snapshot = resultOf<{ snapshot: StackResultSnapshot }>(
      response,
    ).snapshot;
    expect(snapshot).not.toHaveProperty("enableCoating");
    expect(snapshot).not.toHaveProperty("coatingHeightMm");
    expect(snapshot.activeNozzleSizeMm).toBe(0.4);
  });

  it("omits the nozzle hint when the settings source is unavailable", async () => {
    const ctx = setup();
    ctx.setHints({ coating: DEFAULT_HINTS.coating, nozzleSize: null });
    const response = await ctx.host().dispatch(
      request("stackResult.read", {}),
    );
    const snapshot = resultOf<{ snapshot: StackResultSnapshot }>(
      response,
    ).snapshot;
    expect(snapshot).not.toHaveProperty("activeNozzleSizeMm");
    expect(snapshot.enableCoating).toBe(true);
  });

  it.each([
    ["0.2", 0.2],
    ["0.6", 0.6],
    ["2.0", 2],
    ["2", 2],
    ["0", null],
    ["-0.4", null],
    ["2.5", null],
    ["not-a-size", null],
    ["", null],
  ] as const)(
    "normalizes a nozzle size of %j to %j mm",
    async (raw, expected) => {
      const ctx = setup();
      ctx.setHints({
        coating: DEFAULT_HINTS.coating,
        nozzleSize: { raw },
      });
      const response = await ctx.host().dispatch(
        request("stackResult.read", {}),
      );
      const snapshot = resultOf<{ snapshot: StackResultSnapshot }>(
        response,
      ).snapshot;
      expect(snapshot.activeNozzleSizeMm).toBe(expected);
    },
  );

  it("returns null for a non-string nozzle size", async () => {
    const ctx = setup();
    ctx.setHints({
      coating: DEFAULT_HINTS.coating,
      nozzleSize: { raw: 0.4 },
    });
    const response = await ctx.host().dispatch(
      request("stackResult.read", {}),
    );
    const snapshot = resultOf<{ snapshot: StackResultSnapshot }>(
      response,
    ).snapshot;
    expect(snapshot.activeNozzleSizeMm).toBeNull();
  });

  it("samples live hints after the read without invalidating the snapshot", async () => {
    const readCalls: Array<(value: StackResultReadResult) => void> = [];
    const ctx = setup({
      readStackSnapshot: vi.fn(
        () =>
          new Promise<StackResultReadResult>((resolve) => {
            readCalls.push(resolve);
          }),
      ),
    });
    const pending = ctx.host().dispatch(
      request("stackResult.read", {}, "read-in-flight"),
    );
    await vi.waitFor(() =>
      expect(ctx.api.readStackSnapshot).toHaveBeenCalledTimes(1),
    );
    // The module keeps editing the coating toggle and nozzle while the read is
    // in flight; hints must follow the newest state without making it stale.
    ctx.setHints({
      coating: { enableCoating: false, modelSurfaceEnabled: false, heightMm: 0.1 },
      nozzleSize: { raw: "0.6" },
    });
    readCalls[0]({ available: true, snapshot: makeSnapshot() });
    const response = await pending;
    expect(response.ok).toBe(true);
    const snapshot = resultOf<{ snapshot: StackResultSnapshot }>(
      response,
    ).snapshot;
    expect(snapshot.contentRevision).toBe(7);
    expect(snapshot.enableCoating).toBe(false);
    expect(snapshot.coatingHeightMm).toBeNull();
    expect(snapshot.activeNozzleSizeMm).toBe(0.6);
  });

  it("rejects a snapshot whose committed revision changed during the read", async () => {
    const readCalls: Array<(value: StackResultReadResult) => void> = [];
    const ctx = setup({
      readStackSnapshot: vi.fn(
        () =>
          new Promise<StackResultReadResult>((resolve) => {
            readCalls.push(resolve);
          }),
      ),
    });
    const pending = ctx.host().dispatch(
      request("stackResult.read", {}, "read-version-conflict"),
    );
    await vi.waitFor(() =>
      expect(ctx.api.readStackSnapshot).toHaveBeenCalledTimes(1),
    );
    ctx.setSession({
      sessionId: "session-1",
      contentCommitStatus: "committed",
      contentRevision: 8,
    });
    readCalls[0]({ available: true, snapshot: makeSnapshot() });
    await expect(pending).resolves.toMatchObject({
      ok: false,
      error: { code: "stack-snapshot-stale", retryable: true },
    });
  });

  it("rejects a snapshot whose converter session changed during the read", async () => {
    const readCalls: Array<(value: StackResultReadResult) => void> = [];
    const ctx = setup({
      readStackSnapshot: vi.fn(
        () =>
          new Promise<StackResultReadResult>((resolve) => {
            readCalls.push(resolve);
          }),
      ),
    });
    const pending = ctx.host().dispatch(
      request("stackResult.read", {}, "read-session-conflict"),
    );
    await vi.waitFor(() =>
      expect(ctx.api.readStackSnapshot).toHaveBeenCalledTimes(1),
    );
    ctx.setSession({
      sessionId: "session-2",
      contentCommitStatus: "committed",
      contentRevision: 7,
    });
    readCalls[0]({ available: true, snapshot: makeSnapshot() });
    await expect(pending).resolves.toMatchObject({
      ok: false,
      error: { code: "stack-snapshot-stale", retryable: true },
    });
  });

  it("passes through an unavailable read reason unchanged", async () => {
    const ctx = setup({
      readStackSnapshot: vi.fn().mockResolvedValue({
        available: false,
        reason: "no-committed-preview",
      }),
    });
    const response = await ctx.host().dispatch(
      request("stackResult.read", {}),
    );
    expect(response).toMatchObject({
      ok: true,
      result: { available: false, reason: "no-committed-preview" },
    });
  });

  it("enforces the aggregate 64 MiB snapshot binary budget", async () => {
    const ctx = setup({
      readStackSnapshot: vi.fn().mockResolvedValue({
        available: true,
        snapshot: makeSnapshot({
          previewImage: {
            mimeType: "image/png",
            widthPx: 1,
            heightPx: 1,
            pngBytes: new ArrayBuffer(4),
          },
          pixelMap: {
            encoding: "uint16-le-row-major",
            widthPx: 2,
            heightPx: 1,
            transparentSentinel: 65535,
            indexBuffer: new ArrayBuffer(4),
          },
        }),
      }),
    });
    expect(() =>
      assertStackResultBinaryBudget(
        {
          previewImage: { pngBytes: new ArrayBuffer(4) },
          pixelMap: { indexBuffer: new ArrayBuffer(4) },
        },
        8,
      ),
    ).not.toThrow();
    const response = await ctx.host().dispatch(
      request("stackResult.read", {}),
    );
    expect(response.ok).toBe(true);
  });

  it("classifies only idle and committed sessions as readable", () => {
    expect(isCommittedSessionStatus("idle")).toBe(true);
    expect(isCommittedSessionStatus("committed")).toBe(true);
    expect(isCommittedSessionStatus("pending")).toBe(false);
    expect(isCommittedSessionStatus("unknown")).toBe(false);
    expect(isCommittedSessionStatus("failed")).toBe(false);
  });
});

describe("Workshop file.download bridge", () => {
  it("creates and clicks the anchor only in the trusted top-level document", async () => {
    const fake = fakeDownloadHost();
    const ctx = setup({}, { downloadHost: fake.host });
    const response = await ctx.host().dispatch(
      request("file.download", downloadPayload(), "download-html"),
    );
    expect(response).toMatchObject({
      ok: true,
      result: {
        status: "triggered",
        fileName: "REPORT-01.html",
        mimeType: "text/html;charset=utf-8",
        sizeBytes: 6,
      },
    });
    expect(fake.hostDocument.createElement).toHaveBeenCalledTimes(1);
    expect(fake.hostDocument.body.appendChild).toHaveBeenCalledTimes(1);
    expect(fake.anchor.click).toHaveBeenCalledTimes(1);
    expect(fake.anchor.remove).toHaveBeenCalledTimes(1);
    expect(fake.anchor.download).toBe("REPORT-01.html");
    expect(fake.anchor.href).toMatch(/^blob:/);
    // The sandboxed module frame never creates or clicks anything.
    expect(fake.sandboxDocument.createElement).not.toHaveBeenCalled();
    expect(fake.sandboxDocument.body.appendChild).not.toHaveBeenCalled();
    expect(JSON.stringify(response)).not.toContain("60,104");
  });

  it("refuses a document that is not the top-level window's own document", () => {
    const fake = fakeDownloadHost();
    expect(() =>
      triggerTrustedBlobDownload("blob:https://host.test/1", "A.html", {
        document: fake.hostDocument,
        window: { document: fake.sandboxDocument },
      } as unknown as TrustedDownloadHost),
    ).toThrowError("A trusted top-level host window is required to download.");
    expect(fake.sandboxDocument.createElement).not.toHaveBeenCalled();
  });

  it("copies the bytes into a blob with the declared MIME type", async () => {
    const ctx = setup();
    await ctx.host().dispatch(
      request("file.download", downloadPayload(), "download-blob"),
    );
    const blob = (
      ctx.createObjectUrl as unknown as { mock: { calls: Array<[Blob]> } }
    ).mock.calls[0][0];
    expect(blob.size).toBe(6);
    expect(blob.type).toBe("text/html;charset=utf-8");
  });

  it("keeps two staggered leases independent and rejects a third", async () => {
    vi.useFakeTimers();
    const ctx = setup();
    const first = await ctx.host().dispatch(
      request("file.download", downloadPayload(), "download-1"),
    );
    expect(first).toMatchObject({ ok: true });

    vi.advanceTimersByTime(30_000);
    const second = await ctx.host().dispatch(
      request("file.download", downloadPayload(), "download-2"),
    );
    expect(second).toMatchObject({ ok: true });

    const third = await ctx.host().dispatch(
      request("file.download", downloadPayload(), "download-3"),
    );
    expect(third).toMatchObject({
      ok: false,
      error: { code: "rpc-rate-limited", retryable: true },
    });
    expect(ctx.createObjectUrl).toHaveBeenCalledTimes(2);

    // The first URL expires 60 s after its own creation.
    vi.advanceTimersByTime(29_999);
    expect(ctx.revokeObjectUrl).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(ctx.revokeObjectUrl).toHaveBeenCalledTimes(1);
    // The second URL keeps its own 60 s window.
    vi.advanceTimersByTime(29_999);
    expect(ctx.revokeObjectUrl).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(1);
    expect(ctx.revokeObjectUrl).toHaveBeenCalledTimes(2);

    // A freed slot accepts a new download again.
    const fourth = await ctx.host().dispatch(
      request("file.download", downloadPayload(), "download-4"),
    );
    expect(fourth).toMatchObject({ ok: true });
    expect(ctx.createObjectUrl).toHaveBeenCalledTimes(3);
  });

  it("does not revoke a triggered URL when the RPC reply times out", async () => {
    vi.useFakeTimers();
    const ctx = setup({}, {
      triggerDownload: vi.fn(
        (_url: string, _fileName: string, _signal: AbortSignal) =>
          new Promise<void>(() => undefined),
      ),
    });
    const pending = ctx.host().dispatch(
      request("file.download", downloadPayload(), "download-hangs"),
    );
    await vi.waitFor(() =>
      expect(ctx.triggerDownload).toHaveBeenCalledTimes(1),
    );
    vi.advanceTimersByTime(30_000);
    await expect(pending).resolves.toMatchObject({
      ok: false,
      error: { code: "rpc-timeout" },
    });
    expect(ctx.revokeObjectUrl).not.toHaveBeenCalled();
    // The lease still expires on its own 60 s schedule.
    vi.advanceTimersByTime(30_000);
    expect(ctx.revokeObjectUrl).toHaveBeenCalledTimes(1);
  });

  it("cleans up the node, URL, timer, and slot when the trigger fails", async () => {
    const ctx = setup({}, {
      triggerDownload: vi.fn().mockRejectedValue(new Error("click failed")),
    });
    const response = await ctx.host().dispatch(
      request("file.download", downloadPayload(), "download-fails"),
    );
    expect(response).toMatchObject({
      ok: false,
      error: { code: "file-download-failed", retryable: false },
    });
    expect(ctx.revokeObjectUrl).toHaveBeenCalledTimes(1);
    // Both slots remain usable after the failure.
    const recovered = setup();
    for (const name of ["download-a", "download-b"]) {
      const next = await recovered.host().dispatch(
        request("file.download", downloadPayload(), name),
      );
      expect(next).toMatchObject({ ok: true });
    }
    expect(recovered.createObjectUrl).toHaveBeenCalledTimes(2);
  });

  it("releases the reserved slot when the object URL cannot be created", async () => {
    let attempts = 0;
    const createObjectUrl = vi.fn((blob: Blob) => {
      attempts += 1;
      if (attempts === 1) {
        throw new Error("blob URLs are unavailable");
      }
      return `blob:https://host.test/${blob.size}`;
    });
    const ctx = setup({}, { createObjectUrl });
    const failed = await ctx.host().dispatch(
      request("file.download", downloadPayload(), "download-no-blob"),
    );
    expect(failed).toMatchObject({
      ok: false,
      error: { code: "file-download-failed", retryable: false },
    });
    expect(ctx.revokeObjectUrl).not.toHaveBeenCalled();
    expect(ctx.triggerDownload).not.toHaveBeenCalled();

    // The failed attempt freed its slot, so two fresh leases still fit.
    for (const name of ["download-1", "download-2"]) {
      const next = await ctx.host().dispatch(
        request("file.download", downloadPayload(), name),
      );
      expect(next).toMatchObject({ ok: true });
    }
    const third = await ctx.host().dispatch(
      request("file.download", downloadPayload(), "download-3"),
    );
    expect(third).toMatchObject({
      ok: false,
      error: { code: "rpc-rate-limited", retryable: true },
    });
    expect(ctx.createObjectUrl).toHaveBeenCalledTimes(3);
  });

  it("revokes every lease on dispose and refuses to create new URLs", async () => {
    vi.useFakeTimers();
    const ctx = setup();
    await ctx.host().dispatch(
      request("file.download", downloadPayload(), "download-1"),
    );
    await ctx.host().dispatch(
      request("file.download", downloadPayload(), "download-2"),
    );
    ctx.bridge.dispose();
    expect(ctx.revokeObjectUrl).toHaveBeenCalledTimes(2);

    const closed = await ctx.host().dispatch(
      request("file.download", downloadPayload(), "download-closed"),
    );
    expect(closed).toMatchObject({
      ok: false,
      error: { code: "file-download-failed", retryable: false },
    });
    expect(ctx.createObjectUrl).toHaveBeenCalledTimes(2);

    vi.advanceTimersByTime(60_000);
    expect(ctx.revokeObjectUrl).toHaveBeenCalledTimes(2);
  });

  it("drops an in-flight download that completes after dispose and activate", async () => {
    const calls: Array<{ resolve: () => void; signal: AbortSignal }> = [];
    const ctx = setup({}, {
      triggerDownload: vi.fn(
        (_url: string, _fileName: string, signal: AbortSignal) =>
          new Promise<void>((resolve) => {
            calls.push({ resolve, signal });
          }),
      ),
    });
    const pending = ctx.host().dispatch(
      request("file.download", downloadPayload(), "download-in-flight"),
    );
    await vi.waitFor(() =>
      expect(ctx.triggerDownload).toHaveBeenCalledTimes(1),
    );
    expect(calls[0].signal.aborted).toBe(false);
    ctx.bridge.dispose();
    ctx.bridge.activate();
    expect(calls[0].signal.aborted).toBe(true);
    expect(ctx.revokeObjectUrl).toHaveBeenCalledTimes(1);
    calls[0].resolve();
    await expect(pending).resolves.toMatchObject({
      ok: false,
      error: { code: "file-download-failed" },
    });
    // The late completion must not revoke the same URL twice.
    expect(ctx.revokeObjectUrl).toHaveBeenCalledTimes(1);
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

    ctx.bridge.activate();
    const reopened = await ctx.host().dispatch(
      request("stackResult.read", {}, "read-after-activate"),
    );
    expect(reopened.ok).toBe(true);
    expect(resultOf<{ available: boolean }>(reopened).available).toBe(true);
    expect(ctx.api.readStackSnapshot).toHaveBeenCalledTimes(1);
  });

  it("discards an in-flight stack read that completes after dispose and activate", async () => {
    const readCall: {
      resolve: (value: StackResultReadResult) => void;
      signal: AbortSignal | null;
    } = { resolve: () => undefined, signal: null };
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

    readCall.resolve({ available: true, snapshot: makeSnapshot() });
    await expect(pendingRead).resolves.toMatchObject({
      ok: false,
      error: { code: "stack-result-unavailable" },
    });
  });
});
