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

function pngBase64(widthPx: number, heightPx: number): string {
  const bytes = new Uint8Array(34);
  bytes.set([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
  bytes.set([0, 0, 0, 13, 0x49, 0x48, 0x44, 0x52], 8);
  const view = new DataView(bytes.buffer);
  view.setUint32(16, widthPx, false);
  view.setUint32(20, heightPx, false);
  bytes.set([8, 6, 0, 0, 0], 24);
  return btoa(String.fromCharCode(...bytes));
}

function wireSourceImage(overrides: Record<string, unknown> = {}) {
  return {
    mimeType: "image/png",
    widthPx: 2,
    heightPx: 2,
    pngBase64: pngBase64(2, 2),
    ...overrides,
  };
}

function legacyExtraField422(): Record<string, unknown> {
  return {
    response: {
      status: 422,
      data: {
        detail: [
          {
            type: "extra_forbidden",
            loc: ["body", "includeSourceImage"],
            msg: "Extra inputs are not permitted",
            input: true,
          },
        ],
      },
    },
  };
}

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

  it("omits includeSourceImage from the HTTP body unless strictly true", async () => {
    mocks.post.mockResolvedValue({
      data: { available: true, snapshot: wireSnapshot() },
    });
    await stackResultApi.readStackSnapshot(
      "session-1",
      {
        includePreviewPng: true,
        includePixelMap: true,
        includeSourceImage: false,
      },
      SIGNAL,
    );
    expect(mocks.post).toHaveBeenCalledTimes(1);
    const body = mocks.post.mock.calls[0][1] as Record<string, unknown>;
    expect(body).toEqual({
      sessionId: "session-1",
      includePreviewPng: true,
      includePixelMap: true,
    });
    expect(Object.keys(body)).not.toContain("includeSourceImage");
  });

  it("forwards includeSourceImage: true and returns a whitelisted plain ArrayBuffer source image", async () => {
    mocks.post.mockResolvedValue({
      data: {
        available: true,
        snapshot: wireSnapshot({ sourceImage: wireSourceImage() }),
      },
    });
    const result = await stackResultApi.readStackSnapshot(
      "session-1",
      {
        includePreviewPng: true,
        includePixelMap: true,
        includeSourceImage: true,
      },
      SIGNAL,
    );
    expect(mocks.post).toHaveBeenCalledWith(
      "/convert/stack-snapshot",
      {
        sessionId: "session-1",
        includePreviewPng: true,
        includePixelMap: true,
        includeSourceImage: true,
      },
      expect.objectContaining({ signal: SIGNAL, suppressErrorTicket: true }),
    );
    expect(result.available).toBe(true);
    if (!result.available) return;
    const sourceImage = result.snapshot.sourceImage;
    expect(sourceImage).toBeDefined();
    expect(Object.keys(sourceImage ?? {}).sort()).toEqual([
      "heightPx",
      "mimeType",
      "pngBuffer",
      "widthPx",
    ]);
    expect(sourceImage?.mimeType).toBe("image/png");
    expect(sourceImage?.widthPx).toBe(2);
    expect(sourceImage?.heightPx).toBe(2);
    expect(sourceImage?.pngBuffer).toBeInstanceOf(ArrayBuffer);
    expect(Object.prototype.toString.call(sourceImage?.pngBuffer)).toBe(
      "[object ArrayBuffer]",
    );
    expect(sourceImage?.pngBuffer.byteLength).toBe(34);
    expect(sourceImage && "pngBase64" in sourceImage).toBe(false);
    expect(JSON.stringify(result.snapshot)).not.toContain("pngBase64");
    expect(JSON.stringify(result.snapshot)).not.toContain("iVBOR");
  });

  it("strips an unsolicited sourceImage when includeSourceImage is absent or false", async () => {
    const optionsList = [
      { includePreviewPng: true, includePixelMap: true },
      {
        includePreviewPng: true,
        includePixelMap: true,
        includeSourceImage: false,
      },
    ];
    for (const options of optionsList) {
      mocks.post.mockReset();
      mocks.post.mockResolvedValue({
        data: {
          available: true,
          snapshot: wireSnapshot({
            sourceImage: wireSourceImage({
              pngBase64: "not-valid-base64!!",
              privatePath: "secret",
            }),
          }),
        },
      });
      const result = await stackResultApi.readStackSnapshot(
        "session-1",
        options,
        SIGNAL,
      );
      const body = mocks.post.mock.calls[0][1] as Record<string, unknown>;
      expect(Object.keys(body)).not.toContain("includeSourceImage");
      expect(result.available).toBe(true);
      if (!result.available) continue;
      expect("sourceImage" in result.snapshot).toBe(false);
      expect(JSON.stringify(result.snapshot)).not.toContain("secret");
      expect(JSON.stringify(result.snapshot)).not.toContain("pngBase64");
    }
  });

  it("keeps a baseline opt-in snapshot successful when sourceImage is absent", async () => {
    mocks.post.mockResolvedValue({
      data: { available: true, snapshot: wireSnapshot() },
    });
    const result = await stackResultApi.readStackSnapshot(
      "session-1",
      {
        includePreviewPng: true,
        includePixelMap: true,
        includeSourceImage: true,
      },
      SIGNAL,
    );
    expect(result.available).toBe(true);
    if (!result.available) return;
    expect("sourceImage" in result.snapshot).toBe(false);
  });

  it("rejects malformed or extra wire sourceImage fields with rpc-payload-invalid", async () => {
    const validPng = pngBase64(2, 2);
    const malformedSourceImages: Array<[string, unknown]> = [
      ["null", null],
      ["array", [wireSourceImage()]],
      ["string", "image"],
      ["missing-field", { mimeType: "image/png", widthPx: 2, heightPx: 2 }],
      ["extra-field", { ...wireSourceImage(), pngBuffer: new ArrayBuffer(1) }],
      ["private-field", { ...wireSourceImage(), path: "/tmp/source.png" }],
      ["wrong-mime", wireSourceImage({ mimeType: "image/jpeg" })],
      ["wrong-dimensions", wireSourceImage({ widthPx: 3 })],
      ["non-integer-dimensions", wireSourceImage({ widthPx: 2.5 })],
      ["out-of-range-dimensions", wireSourceImage({ widthPx: 16385 })],
      ["png-dimension-mismatch", wireSourceImage({ pngBase64: pngBase64(1, 2) })],
      [
        "bad-png-signature",
        wireSourceImage({ pngBase64: btoa("0123456789abcdefghijklmnopqrstuvwxyz") }),
      ],
      ["empty-base64", wireSourceImage({ pngBase64: "" })],
      ["data-url", wireSourceImage({ pngBase64: `data:image/png;base64,${validPng}` })],
      ["unpadded-base64", wireSourceImage({ pngBase64: validPng.replace(/=+$/, "") })],
      ["invalid-base64-chars", wireSourceImage({ pngBase64: "!!!!" })],
      ["base64-not-string", wireSourceImage({ pngBase64: { value: validPng } })],
      [
        "png-buffer-instead-of-base64",
        {
          mimeType: "image/png",
          widthPx: 2,
          heightPx: 2,
          pngBuffer: new ArrayBuffer(34),
        },
      ],
    ];
    for (const [name, sourceImage] of malformedSourceImages) {
      mocks.post.mockReset();
      mocks.post.mockResolvedValue({
        data: {
          available: true,
          snapshot: wireSnapshot({ sourceImage }),
        },
      });
      await expect(
        stackResultApi.readStackSnapshot(
          "session-1",
          {
            includePreviewPng: true,
            includePixelMap: true,
            includeSourceImage: true,
          },
          SIGNAL,
        ),
        name,
      ).rejects.toMatchObject({ code: "rpc-payload-invalid" });
    }
  });

  it("rejects a source image whose dimensions disagree with the pixel map", async () => {
    mocks.post.mockResolvedValue({
      data: {
        available: true,
        snapshot: wireSnapshot({
          sourceImage: wireSourceImage(),
          pixelMap: {
            encoding: "uint16-le-row-major",
            widthPx: 3,
            heightPx: 2,
            transparentSentinel: 65535,
            indexBufferBase64: "AAAA",
          },
        }),
      },
    });
    await expect(
      stackResultApi.readStackSnapshot(
        "session-1",
        {
          includePreviewPng: true,
          includePixelMap: true,
          includeSourceImage: true,
        },
        SIGNAL,
      ),
    ).rejects.toMatchObject({ code: "rpc-payload-invalid" });
  });

  it("rejects an over-budget source image from its padded length before decoding", async () => {
    // Preview (8 B) plus pixel map (8 B) leave 67,108,848 bytes. This standard
    // padded base64 string encodes 67,108,849 bytes: one byte over the cap.
    const oversizedBase64 = `${"A".repeat(89_478_466)}==`;
    mocks.post.mockResolvedValue({
      data: {
        available: true,
        snapshot: wireSnapshot({
          sourceImage: wireSourceImage({ pngBase64: oversizedBase64 }),
        }),
      },
    });
    await expect(
      stackResultApi.readStackSnapshot(
        "session-1",
        {
          includePreviewPng: true,
          includePixelMap: true,
          includeSourceImage: true,
        },
        SIGNAL,
      ),
    ).rejects.toMatchObject({ code: "rpc-binary-too-large" });
  });
});

describe("stackResultApi legacy includeSourceImage fallback", () => {
  const optInOptions = {
    includePreviewPng: true,
    includePixelMap: false,
    includeSourceImage: true,
  };

  it("retries exactly once without includeSourceImage on a field-specific 422", async () => {
    mocks.post
      .mockRejectedValueOnce(legacyExtraField422())
      .mockResolvedValueOnce({
        data: { available: true, snapshot: wireSnapshot() },
      });
    const result = await stackResultApi.readStackSnapshot(
      "session-1",
      optInOptions,
      SIGNAL,
    );
    expect(mocks.post).toHaveBeenCalledTimes(2);
    expect(mocks.post.mock.calls[0][1]).toEqual({
      sessionId: "session-1",
      includePreviewPng: true,
      includePixelMap: false,
      includeSourceImage: true,
    });
    expect(mocks.post.mock.calls[1][1]).toEqual({
      sessionId: "session-1",
      includePreviewPng: true,
      includePixelMap: false,
    });
    expect(
      Object.keys(mocks.post.mock.calls[1][1] as Record<string, unknown>),
    ).not.toContain("includeSourceImage");
    expect(mocks.post.mock.calls[1][2]).toMatchObject({
      signal: SIGNAL,
      suppressErrorTicket: true,
    });
    expect(result.available).toBe(true);
    if (!result.available) return;
    expect("sourceImage" in result.snapshot).toBe(false);
  });

  it("retries no more than once when the legacy 422 repeats", async () => {
    mocks.post
      .mockRejectedValueOnce(legacyExtraField422())
      .mockRejectedValueOnce(legacyExtraField422());
    await expect(
      stackResultApi.readStackSnapshot("session-1", optInOptions, SIGNAL),
    ).rejects.toMatchObject({ code: "rpc-payload-invalid" });
    expect(mocks.post).toHaveBeenCalledTimes(2);
  });

  it("accepts the alternate extra-field 422 error shape for the retry", async () => {
    mocks.post
      .mockRejectedValueOnce({
        response: {
          status: 422,
          data: {
            detail: [
              {
                type: "value_error.extra",
                loc: ["body", "includeSourceImage"],
                msg: "extra fields not permitted",
              },
            ],
          },
        },
      })
      .mockResolvedValueOnce({
        data: { available: true, snapshot: wireSnapshot() },
      });
    await expect(
      stackResultApi.readStackSnapshot("session-1", optInOptions, SIGNAL),
    ).resolves.toMatchObject({ available: true });
    expect(mocks.post).toHaveBeenCalledTimes(2);
  });

  it("never retries when includeSourceImage was not requested", async () => {
    mocks.post.mockRejectedValueOnce(legacyExtraField422());
    await expect(
      stackResultApi.readStackSnapshot(
        "session-1",
        { includePreviewPng: true, includePixelMap: false },
        SIGNAL,
      ),
    ).rejects.toMatchObject({ code: "rpc-payload-invalid" });
    expect(mocks.post).toHaveBeenCalledTimes(1);
  });

  it("never retries other 422 shapes or non-validation failures", async () => {
    const noRetryCases: Array<{
      name: string;
      error: unknown;
      code: string;
    }> = [
      {
        name: "other field",
        error: {
          response: {
            status: 422,
            data: {
              detail: [
                {
                  type: "extra_forbidden",
                  loc: ["body", "sessionId"],
                  msg: "Extra inputs are not permitted",
                },
              ],
            },
          },
        },
        code: "rpc-payload-invalid",
      },
      {
        name: "mixed fields",
        error: {
          response: {
            status: 422,
            data: {
              detail: [
                {
                  type: "extra_forbidden",
                  loc: ["body", "includeSourceImage"],
                  msg: "Extra inputs are not permitted",
                },
                {
                  type: "string_type",
                  loc: ["body", "sessionId"],
                  msg: "Input should be a valid string",
                },
              ],
            },
          },
        },
        code: "rpc-payload-invalid",
      },
      {
        name: "non-extra error on the same field",
        error: {
          response: {
            status: 422,
            data: {
              detail: [
                {
                  type: "bool_parsing",
                  loc: ["body", "includeSourceImage"],
                  msg: "Input should be a valid boolean",
                },
              ],
            },
          },
        },
        code: "rpc-payload-invalid",
      },
      {
        name: "wrong status",
        error: {
          response: {
            status: 400,
            data: {
              detail: [
                {
                  type: "extra_forbidden",
                  loc: ["body", "includeSourceImage"],
                  msg: "Extra inputs are not permitted",
                },
              ],
            },
          },
        },
        code: "rpc-payload-invalid",
      },
      {
        name: "object detail",
        error: {
          response: {
            status: 422,
            data: {
              detail: { code: "rpc-payload-invalid", message: "bad" },
            },
          },
        },
        code: "rpc-payload-invalid",
      },
      {
        name: "permission denied",
        error: {
          response: {
            status: 403,
            data: {
              detail: { code: "permission-denied", message: "no" },
            },
          },
        },
        code: "permission-denied",
      },
      {
        name: "uncommitted",
        error: {
          response: {
            status: 409,
            data: {
              detail: { code: "stack-result-uncommitted", recoverable: true },
            },
          },
        },
        code: "stack-result-uncommitted",
      },
      {
        name: "aborted request",
        error: { code: "ERR_CANCELED" },
        code: "rpc-timeout",
      },
      {
        name: "network failure",
        error: new Error("boom"),
        code: "stack-result-unavailable",
      },
    ];
    for (const { name, error, code } of noRetryCases) {
      mocks.post.mockReset();
      mocks.post.mockRejectedValueOnce(error);
      await expect(
        stackResultApi.readStackSnapshot("session-1", optInOptions, SIGNAL),
        name,
      ).rejects.toMatchObject({ code });
      expect(mocks.post, name).toHaveBeenCalledTimes(1);
    }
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
