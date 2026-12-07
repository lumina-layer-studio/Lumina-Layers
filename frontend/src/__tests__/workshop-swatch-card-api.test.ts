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
  buildApiResourceUrl: (relativePath: string) => relativePath,
  assertResourceDownloadAvailable: vi.fn(),
}));

import { swatchCardApi, toSwatchCardHttpError } from "../api/swatchCard";
import { WorkshopRpcHandlerError } from "../workshop/runtime/rpcHost";

const SIGNAL = new AbortController().signal;

const LAYOUT = {
  columns: 8,
  swatchWidthMm: 12,
  swatchHeightMm: 12,
  gapMm: 1.6,
  marginMm: 3,
  spacerThickMm: null,
  includeOrientationNotch: true,
};

function wireArtifact(overrides: Record<string, unknown> = {}) {
  return {
    downloadToken: "dl_backend0000000000001",
    fileId: "file-1",
    fileName: "CARD-01.3mf",
    mimeType: "model/3mf",
    sizeBytes: 1024,
    expiresAt: "2026-12-04T01:00:00Z",
    cardIndex: 1,
    entryCount: 1,
    plateWidthMm: 100,
    plateHeightMm: 100,
    totalThicknessMm: 1.2,
    warnings: [],
    ...overrides,
  };
}

afterEach(() => {
  mocks.post.mockReset();
});

describe("swatchCardApi contract alignment", () => {
  it("reads the nested { kind, artifact } envelope and keeps the backend token", async () => {
    mocks.post.mockResolvedValue({
      data: { kind: "card", artifact: wireArtifact() },
    });

    const artifact = await swatchCardApi.generateCard(
      "session-1",
      "snap_backend000000001",
      {
        cardIndex: 1,
        totalCards: 1,
        cardTitle: "Card 1",
        entryIds: ["e_0000000000000001"],
        layout: LAYOUT,
        useActiveConverterTarget: true,
      },
      SIGNAL,
    );

    expect(artifact).toMatchObject({
      fileId: "file-1",
      backendDownloadToken: "dl_backend0000000000001",
      fileName: "CARD-01.3mf",
      mimeType: "model/3mf",
    });
    expect(mocks.post).toHaveBeenCalledWith(
      "/convert/swatch-card",
      expect.objectContaining({
        sessionId: "session-1",
        snapshotId: "snap_backend000000001",
        mode: "card",
        useActiveConverterTarget: true,
      }),
      expect.objectContaining({ signal: SIGNAL, suppressErrorTicket: true }),
    );
  });

  it("forwards active converter device parameters on card requests", async () => {
    mocks.post.mockResolvedValue({
      data: { kind: "card", artifact: wireArtifact() },
    });

    await swatchCardApi.generateCard(
      "session-1",
      "snap_backend000000001",
      {
        cardIndex: 1,
        totalCards: 1,
        cardTitle: "Card 1",
        entryIds: ["e_0000000000000001"],
        layout: LAYOUT,
        useActiveConverterTarget: true,
        printerId: "bambu-x1c",
        slicer: "OrcaSlicer",
        nozzleSize: "0.6",
        deviceProfileId: "OrcaSlicer:bbl:bambu-lab-x1c:0.6",
        buildPlateId: "Textured PEI Plate",
        custom3mfTemplateId: "tpl-abc",
        enableWipeTowerAutoPlacement: false,
      },
      SIGNAL,
    );

    const body = mocks.post.mock.calls[0][1] as Record<string, unknown>;
    expect(body).toMatchObject({
      printerId: "bambu-x1c",
      slicer: "OrcaSlicer",
      nozzleSize: "0.6",
      deviceProfileId: "OrcaSlicer:bbl:bambu-lab-x1c:0.6",
      buildPlateId: "Textured PEI Plate",
      custom3mfTemplateId: "tpl-abc",
      enableWipeTowerAutoPlacement: false,
    });
  });

  it("omits unset active converter target fields from the request body", async () => {
    mocks.post.mockResolvedValue({
      data: { kind: "card", artifact: wireArtifact() },
    });

    await swatchCardApi.generateCard(
      "session-1",
      "snap_backend000000001",
      {
        cardIndex: 1,
        totalCards: 1,
        cardTitle: "Card 1",
        entryIds: ["e_0000000000000001"],
        layout: LAYOUT,
      },
      SIGNAL,
    );

    const body = mocks.post.mock.calls[0][1] as Record<string, unknown>;
    for (const key of [
      "printerId",
      "slicer",
      "nozzleSize",
      "deviceProfileId",
      "buildPlateId",
      "custom3mfTemplateId",
      "enableWipeTowerAutoPlacement",
    ]) {
      expect(body).not.toHaveProperty(key);
    }
  });

  it("serializes the optional layout fields and omits unset ones", async () => {
    mocks.post.mockResolvedValue({
      data: { kind: "card", artifact: wireArtifact() },
    });

    const baseRequest = {
      cardIndex: 1,
      totalCards: 1,
      cardTitle: "Card 1",
      entryIds: ["e_0000000000000001"],
      useActiveConverterTarget: true,
    };

    await swatchCardApi.generateCard(
      "session-1",
      "snap_backend000000001",
      {
        ...baseRequest,
        layout: {
          ...LAYOUT,
          separateBacking: true,
          enableCoating: true,
          coatingHeightMm: 0.06,
        },
      },
      SIGNAL,
    );
    expect(mocks.post.mock.calls[0][1]).toMatchObject({
      layout: {
        ...LAYOUT,
        separateBacking: true,
        enableCoating: true,
        coatingHeightMm: 0.06,
      },
    });

    mocks.post.mockClear();
    mocks.post.mockResolvedValue({
      data: { kind: "card", artifact: wireArtifact() },
    });
    await swatchCardApi.generateCard(
      "session-1",
      "snap_backend000000001",
      { ...baseRequest, layout: LAYOUT },
      SIGNAL,
    );
    const legacyLayout = (
      mocks.post.mock.calls[0][1] as { layout: Record<string, unknown> }
    ).layout;
    expect(legacyLayout).toEqual(LAYOUT);
    expect(legacyLayout).not.toHaveProperty("separateBacking");
    expect(legacyLayout).not.toHaveProperty("enableCoating");
    expect(legacyLayout).not.toHaveProperty("coatingHeightMm");
  });

  it("sends the exact bundle payload with cardDownloadTokens and no file IDs", async () => {
    mocks.post.mockResolvedValue({
      data: {
        kind: "bundle",
        artifact: wireArtifact({
          downloadToken: "dl_bundle000000000001",
          fileId: "file-bundle",
          fileName: "DECK.zip",
          mimeType: "application/zip",
          cardIndex: null,
        }),
      },
    });

    await swatchCardApi.generateBundle(
      "session-1",
      "snap_backend000000001",
      {
        bundleTitle: "Deck",
        cardDownloadTokens: ["dl_card000000000001", "dl_card000000000002"],
      },
      SIGNAL,
    );

    const body = mocks.post.mock.calls[0][1] as Record<string, unknown>;
    expect(Object.keys(body).sort()).toEqual(
      ["bundleTitle", "cardDownloadTokens", "mode", "sessionId", "snapshotId"].sort(),
    );
    expect(body).toEqual({
      sessionId: "session-1",
      snapshotId: "snap_backend000000001",
      mode: "bundle",
      bundleTitle: "Deck",
      cardDownloadTokens: ["dl_card000000000001", "dl_card000000000002"],
    });
    expect(body).not.toHaveProperty("cardFileIds");
  });

  it("rejects an incomplete artifact envelope", async () => {
    mocks.post.mockResolvedValue({ data: { kind: "card" } });
    await expect(
      swatchCardApi.generateCard(
        "session-1",
        "snap_backend000000001",
        {
          cardIndex: 1,
          totalCards: 1,
          cardTitle: "Card 1",
          entryIds: ["e_0000000000000001"],
          layout: LAYOUT,
        },
        SIGNAL,
      ),
    ).rejects.toThrowError("Workshop swatch-card response is incomplete.");
  });
});

describe("toSwatchCardHttpError", () => {
  it("passes through whitelisted contract codes with backend recoverable", () => {
    const error = toSwatchCardHttpError(
      {
        response: {
          data: {
            detail: {
              code: "swatch-card-busy",
              message: "busy",
              recoverable: true,
            },
          },
        },
      },
      "swatch-card-export-failed",
      "fallback",
    );
    expect(error).toBeInstanceOf(WorkshopRpcHandlerError);
    expect(error.code).toBe("swatch-card-busy");
    expect(error.retryable).toBe(true);
  });

  it("maps list-shaped FastAPI 422 detail to rpc-payload-invalid", () => {
    const error = toSwatchCardHttpError(
      {
        response: {
          data: {
            detail: [{ loc: ["body", "cardIndex"], msg: "bad", type: "int" }],
          },
        },
      },
      "swatch-card-export-failed",
      "fallback",
    );
    expect(error.code).toBe("rpc-payload-invalid");
    expect(error.retryable).toBe(false);
  });

  it("degrades unknown codes and sanitizes the message", () => {
    const error = toSwatchCardHttpError(
      {
        response: {
          data: {
            detail: {
              code: "swatch-card-input-invalid",
              message: "C:\\Users\\secret\\pipeline.py",
              recoverable: false,
            },
          },
        },
      },
      "swatch-card-export-failed",
      "fallback",
    );
    expect(error.code).toBe("swatch-card-export-failed");
    expect(error.retryable).toBe(true);
    expect(error.message).not.toContain("secret");
    expect(error.message).not.toContain("pipeline");
  });

  it("maps an aborted request to rpc-timeout", () => {
    const error = toSwatchCardHttpError(
      { __CANCEL__: true },
      "swatch-card-export-failed",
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
      toSwatchCardHttpError(
        original,
        "swatch-card-export-failed",
        "fallback",
      ),
    ).toBe(original);
  });
});
