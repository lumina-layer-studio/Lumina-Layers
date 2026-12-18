import { afterEach, describe, expect, it, vi } from "vitest";

/**
 * Contract-anchoring tests for the host HTTP client. The backend mirrors the
 * frozen RPC schema in its JSON body, so these assertions pin the exact wire
 * shape independently of the bridge mocks.
 * 宿主 HTTP 客户端的契约锚定测试：独立于桥接 mock，直接断言真实 HTTP 载荷。
 */

const mocks = vi.hoisted(() => ({
  post: vi.fn(),
}));

vi.mock("../api/client", () => ({
  default: { post: mocks.post },
}));

import { stackResultApi, toStackResultHttpError } from "../api/stackResult";
import { WorkshopRpcHandlerError } from "../workshop/runtime/rpcHost";

const SIGNAL = new AbortController().signal;

function wireSnapshot(overrides: Record<string, unknown> = {}) {
  return {
    snapshotId: "snap_backend000000001",
    capturedAt: "2026-12-12T00:00:00Z",
    expiresAt: "2026-12-12T00:15:00Z",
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
      imageWidthPx: 2,
      imageHeightPx: 2,
      solidPixelCount: 3,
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
    entries: [
      {
        entryIndex: 0,
        entryId: "e_0000000000000001",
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
        pixelCount: 3,
        areaRatio: 0.75,
        bboxPx: [0, 0, 1, 1],
        representativePixelPx: [0, 0],
      },
    ],
    previewImage: {
      mimeType: "image/png",
      widthPx: 2,
      heightPx: 2,
      pngBase64: "iVBORw0KGgo=",
    },
    pixelMap: {
      encoding: "uint16-le-row-major",
      widthPx: 2,
      heightPx: 2,
      transparentSentinel: 65535,
      indexBufferBase64: "AAABAAEA//8=",
    },
    ...overrides,
  };
}

afterEach(() => {
  mocks.post.mockReset();
});

describe("stackResultApi contract alignment", () => {
  it("posts only the closed read request to the stack-snapshot endpoint", async () => {
    mocks.post.mockResolvedValue({
      data: { available: true, snapshot: wireSnapshot() },
    });

    const result = await stackResultApi.readStackSnapshot(
      "session-1",
      { includePreviewPng: true, includePixelMap: false },
      SIGNAL,
    );

    expect(mocks.post).toHaveBeenCalledTimes(1);
    expect(mocks.post).toHaveBeenCalledWith(
      "/convert/stack-snapshot",
      {
        sessionId: "session-1",
        includePreviewPng: true,
        includePixelMap: false,
      },
      expect.objectContaining({ signal: SIGNAL, suppressErrorTicket: true }),
    );
    expect(result).toMatchObject({
      available: true,
      snapshot: { snapshotId: "snap_backend000000001", contentRevision: 7 },
    });
  });

  it("decodes base64 preview and pixel buffers into plain ArrayBuffers", async () => {
    mocks.post.mockResolvedValue({
      data: { available: true, snapshot: wireSnapshot() },
    });

    const result = await stackResultApi.readStackSnapshot(
      "session-1",
      { includePreviewPng: true, includePixelMap: true },
      SIGNAL,
    );
    expect(result.available).toBe(true);
    if (!result.available) return;
    const { previewImage, pixelMap } = result.snapshot;
    expect(previewImage?.pngBytes).toBeInstanceOf(ArrayBuffer);
    expect(previewImage?.pngBytes.byteLength).toBe(8);
    expect(pixelMap?.indexBuffer).toBeInstanceOf(ArrayBuffer);
    expect(pixelMap?.indexBuffer.byteLength).toBe(8);
    expect(pixelMap?.transparentSentinel).toBe(65535);
    expect(result.snapshot.previewImage?.mimeType).toBe("image/png");
  });

  it("passes through the closed unavailable reasons", async () => {
    mocks.post.mockResolvedValue({
      data: { available: false, reason: "no-active-session" },
    });
    await expect(
      stackResultApi.readStackSnapshot(
        "session-1",
        { includePreviewPng: true, includePixelMap: true },
        SIGNAL,
      ),
    ).resolves.toEqual({
      available: false,
      reason: "no-active-session",
    });
  });

  it("degrades an unknown unavailable reason to no-committed-preview", async () => {
    mocks.post.mockResolvedValue({
      data: { available: false, reason: "something-else" },
    });
    await expect(
      stackResultApi.readStackSnapshot(
        "session-1",
        { includePreviewPng: true, includePixelMap: true },
        SIGNAL,
      ),
    ).resolves.toEqual({
      available: false,
      reason: "no-committed-preview",
    });
  });

  it("rejects an incomplete snapshot envelope", async () => {
    mocks.post.mockResolvedValue({ data: { available: true } });
    await expect(
      stackResultApi.readStackSnapshot(
        "session-1",
        { includePreviewPng: true, includePixelMap: true },
        SIGNAL,
      ),
    ).rejects.toThrowError("Workshop stack snapshot response is incomplete.");
  });
});

describe("toStackResultHttpError", () => {
  it.each([
    ["permission-denied", false],
    ["rpc-payload-invalid", false],
    ["rpc-binary-too-large", false],
    ["rpc-rate-limited", true],
    ["rpc-timeout", true],
    ["stack-result-unavailable", true],
    ["stack-result-uncommitted", true],
    ["stack-snapshot-expired", true],
    ["stack-snapshot-stale", true],
    ["stack-result-capacity-exceeded", false],
    ["file-download-failed", false],
  ] as const)(
    "passes through the whitelisted %s code with its fallback retry flag",
    (code, retryable) => {
      const error = toStackResultHttpError(
        { response: { data: { detail: { code, message: "backend detail" } } } },
        "stack-result-unavailable",
        "fallback",
      );
      expect(error).toBeInstanceOf(WorkshopRpcHandlerError);
      expect(error.code).toBe(code);
      expect(error.retryable).toBe(retryable);
      expect(error.message).not.toContain("backend detail");
    },
  );

  it("honors an explicit backend recoverable flag", () => {
    const error = toStackResultHttpError(
      {
        response: {
          data: {
            detail: {
              code: "stack-snapshot-stale",
              message: "revision drifted",
              recoverable: false,
            },
          },
        },
      },
      "stack-result-unavailable",
      "fallback",
    );
    expect(error.code).toBe("stack-snapshot-stale");
    expect(error.retryable).toBe(false);
  });

  it("maps list-shaped FastAPI 422 detail to rpc-payload-invalid", () => {
    const error = toStackResultHttpError(
      {
        response: {
          data: {
            detail: [{ loc: ["body", "sessionId"], msg: "bad", type: "str" }],
          },
        },
      },
      "stack-result-unavailable",
      "fallback",
    );
    expect(error.code).toBe("rpc-payload-invalid");
    expect(error.retryable).toBe(false);
  });

  it("degrades unknown codes and sanitizes the message", () => {
    const error = toStackResultHttpError(
      {
        response: {
          data: {
            detail: {
              code: "internal-export-failed",
              message: "C:\\Users\\secret\\pipeline.py",
              recoverable: true,
            },
          },
        },
      },
      "stack-result-unavailable",
      "fallback",
    );
    expect(error.code).toBe("stack-result-unavailable");
    expect(error.retryable).toBe(true);
    expect(error.message).not.toContain("secret");
    expect(error.message).not.toContain("pipeline");
  });

  it("maps an aborted request to rpc-timeout", () => {
    const error = toStackResultHttpError(
      { __CANCEL__: true },
      "stack-result-unavailable",
      "fallback",
    );
    expect(error.code).toBe("rpc-timeout");
    expect(error.retryable).toBe(true);
  });

  it("preserves an existing WorkshopRpcHandlerError", () => {
    const original = new WorkshopRpcHandlerError(
      "stack-snapshot-stale",
      "stale",
      true,
    );
    expect(
      toStackResultHttpError(
        original,
        "stack-result-unavailable",
        "fallback",
      ),
    ).toBe(original);
  });

  it("exposes no generation or token-download endpoints", () => {
    expect(Object.keys(stackResultApi)).toEqual(["readStackSnapshot"]);
  });
});
