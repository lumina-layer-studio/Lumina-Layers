/**
 * Workshop API 1.3.0 host HTTP client for committed converter stack results
 * and authoritative 1-to-1 swatch-card export.
 *
 * Contract: the Workshop API 1.3.0 ``stack-result.read`` and ``swatch-card.export``
 * payload shapes (see ``docs/workshop-module-development.md``).
 *
 * The backend mirrors the frozen RPC schema in its JSON body. ArrayBuffers are
 * carried as base64 strings on the wire and decoded here so the host can hand
 * the module real structured-cloneable ArrayBuffers. No `session_id`,
 * `/api/files/...` URL, or disk path ever leaves this module except as an
 * opaque host-minted token in `stackSwatchBridge.ts`.
 * 宿主内部 HTTP 客户端：后端返回的二进制以 base64 承载，这里解码为 ArrayBuffer。
 */

import axios from "axios";

import { WorkshopRpcHandlerError } from "../workshop/runtime/rpcHost";
import apiClient, { buildApiResourceUrl } from "./client";

export type StackFilamentRole = "color" | "backing" | "virtual";
export type SwatchCardMimeType = "model/3mf" | "application/zip";

/**
 * Bounded client-buffer download contract (Workshop API 1.3.0). Modules may hand the
 * host a self-contained file (offline HTML/PNG/SVG) instead of a backend
 * token; the host still performs every check and triggers the trusted
 * top-level `blob:` download itself.
 * 客户端缓冲下载只允许这三种强绑定 MIME，且与文件后缀严格配对。
 */
export type SwatchCardClientBufferMimeType =
  | "text/html;charset=utf-8"
  | "image/png"
  | "image/svg+xml";

export type SwatchCardDownloadMimeType =
  | SwatchCardMimeType
  | SwatchCardClientBufferMimeType;

/** Existing token-based download branch (unchanged). */
export interface SwatchCardTokenDownloadRequest {
  downloadToken: string;
  suggestedFileName?: string;
}

/** New bounded client-buffer download branch (never mixed with a token). */
export interface SwatchCardClientBufferDownloadRequest {
  fileName: string;
  mimeType: SwatchCardClientBufferMimeType;
  content: ArrayBuffer;
}

export type SwatchCardDownloadRequest =
  | SwatchCardTokenDownloadRequest
  | SwatchCardClientBufferDownloadRequest;

export interface SwatchCardDownloadResponse {
  status: "triggered";
  fileName: string;
  mimeType: SwatchCardDownloadMimeType;
  sizeBytes: number;
}

export interface StackFilamentSlot {
  slotId: number;
  role: StackFilamentRole;
  displayName: string;
  brand: string | null;
  hex: string;
  rgb: [number, number, number];
  tdMm: number | null;
  isVirtual: boolean;
}

export interface StackUniqueRecipeEntry {
  entryIndex: number;
  entryId: string;
  matchedHex: string;
  matchedRgb: [number, number, number];
  cieLab: [number, number, number];
  cieLch: [number, number, number];
  layerStackTopToBottom: number[];
  effectiveLayerCount: number;
  topFilamentSlotId: number;
  dominantFilamentSlotId: number;
  hasRegionOverride: boolean;
  hasVirtualMaterial: boolean;
  pixelCount: number;
  areaRatio: number;
  bboxPx: [number, number, number, number];
  representativePixelPx: [number, number];
}

export interface StackPreviewImagePayload {
  mimeType: "image/png";
  widthPx: number;
  heightPx: number;
  pngBytes: ArrayBuffer;
}

export interface StackPixelOwnershipMap {
  encoding: "uint16-le-row-major";
  widthPx: number;
  heightPx: number;
  transparentSentinel: 65535;
  indexBuffer: ArrayBuffer;
}

export interface StackResultSnapshot {
  snapshotId: string;
  capturedAt: string;
  expiresAt: string;
  contentRevision: number;
  sourceKind: "raster" | "svg";
  colorMode: string;
  materialSource: "lut" | "material_archive";
  layerOrder: "Top2Bottom";
  maxLayerCount: number;
  dynamicLayerCount: boolean;
  layerHeightMm: number;
  spacerThickMm: number;
  dimensions: {
    imageWidthPx: number;
    imageHeightPx: number;
    solidPixelCount: number;
    physicalWidthMm: number;
    physicalHeightMm: number;
  };
  filaments: StackFilamentSlot[];
  entries: StackUniqueRecipeEntry[];
  previewImage: StackPreviewImagePayload | null;
  pixelMap: StackPixelOwnershipMap | null;
}

export type StackResultReadResult =
  | {
      available: false;
      reason: "no-active-session" | "no-committed-preview";
    }
  | { available: true; snapshot: StackResultSnapshot };

export interface StackResultReadOptions {
  includePreviewPng: boolean;
  includePixelMap: boolean;
}

export interface SwatchCardLayoutRequest {
  columns: number;
  swatchWidthMm: number;
  swatchHeightMm: number;
  gapMm: number;
  marginMm: number;
  spacerThickMm?: number | null;
  includeOrientationNotch: boolean;
  /** Emit a standalone `Backing` part in the same plate. */
  separateBacking?: boolean;
  /** Emit a standalone transparent `Coating` film part. */
  enableCoating?: boolean;
  /** Coating thickness in mm (0.04..0.12). */
  coatingHeightMm?: number;
}

export interface SwatchCardGenerateCardRequest {
  cardIndex: number;
  totalCards: number;
  cardTitle: string;
  entryIds: string[];
  layout: SwatchCardLayoutRequest;
  useActiveConverterTarget?: boolean;
  /** Active converter target copied from the host workspace when enabled. */
  printerId?: string | null;
  slicer?: string | null;
  nozzleSize?: string | null;
  deviceProfileId?: string | null;
  buildPlateId?: string | null;
  custom3mfTemplateId?: string | null;
  enableWipeTowerAutoPlacement?: boolean;
}

export interface SwatchCardGenerateBundleRequest {
  bundleTitle: string;
  /**
   * Backend-minted `artifact.downloadToken` handles for each previously
   * generated card. The contract forbids sending raw file IDs.
   */
  cardDownloadTokens: string[];
}

/** Server response before the host mints a module-scoped download token. */
export interface SwatchCardArtifact {
  fileId: string;
  /** Backend-minted download handle bound to the registered file. */
  backendDownloadToken: string;
  fileName: string;
  mimeType: SwatchCardMimeType;
  sizeBytes: number;
  expiresAt: string;
  cardIndex: number | null;
  entryCount: number;
  plateWidthMm: number | null;
  plateHeightMm: number | null;
  totalThicknessMm: number | null;
  warnings: string[];
}

export interface SwatchCardHttpApi {
  readStackSnapshot(
    sessionId: string,
    options: StackResultReadOptions,
    signal: AbortSignal,
  ): Promise<StackResultReadResult>;
  generateCard(
    sessionId: string,
    backendSnapshotId: string,
    request: SwatchCardGenerateCardRequest,
    signal: AbortSignal,
  ): Promise<SwatchCardArtifact>;
  generateBundle(
    sessionId: string,
    backendSnapshotId: string,
    request: SwatchCardGenerateBundleRequest,
    signal: AbortSignal,
  ): Promise<SwatchCardArtifact>;
}

/** Resolve the top-level host download URL for one registered backend file. */
export function swatchCardFileUrl(fileId: string): string {
  return buildApiResourceUrl(
    `/api/files/${encodeURIComponent(fileId)}`,
  );
}

/**
 * The 14 error codes enumerated by the frozen RPC schema. Backend
 * `detail.code` values outside this set are never forwarded to the sandbox so a
 * compromised or drifting backend cannot inject arbitrary codes.
 * 冻结 RPC 契约中的 14 个错误码白名单；集合外的码一律降级。
 */
export const SWATCH_CARD_CONTRACT_ERROR_CODES: ReadonlySet<string> = new Set([
  "permission-denied",
  "rpc-payload-invalid",
  "rpc-binary-too-large",
  "rpc-rate-limited",
  "rpc-timeout",
  "stack-result-unavailable",
  "stack-result-uncommitted",
  "stack-snapshot-expired",
  "stack-snapshot-stale",
  "swatch-card-capacity-exceeded",
  "swatch-card-entry-unknown",
  "swatch-card-busy",
  "swatch-card-export-failed",
  "swatch-card-download-expired",
]);

/**
 * Sanitized, fixed English guidance per contract code. Backend `message`
 * strings are intentionally ignored so no local path or stack can cross the
 * sandbox boundary.
 * 每个契约码使用固定脱敏文案，绝不转发后端原始消息。
 */
const SWATCH_CARD_ERROR_MESSAGES: Readonly<Record<string, string>> = {
  "permission-denied":
    "The active converter session is not authorized for this operation.",
  "rpc-payload-invalid": "The swatch-card request payload is invalid.",
  "rpc-binary-too-large":
    "The stack result exceeded the supported binary budget.",
  "rpc-rate-limited": "Too many swatch-card requests; retry shortly.",
  "rpc-timeout": "The swatch-card request timed out.",
  "stack-result-unavailable":
    "The committed stack snapshot is no longer available.",
  "stack-result-uncommitted":
    "Finish the current converter edit before reading stack results.",
  "stack-snapshot-expired": "The committed stack snapshot has expired.",
  "stack-snapshot-stale":
    "The converter content changed after this snapshot was read.",
  "swatch-card-capacity-exceeded":
    "The swatch card exceeds the supported color capacity.",
  "swatch-card-entry-unknown":
    "The swatch card references an unknown stack entry.",
  "swatch-card-busy":
    "Another swatch card is still being generated for this module.",
  "swatch-card-export-failed": "The swatch card could not be generated.",
  "swatch-card-download-expired":
    "The swatch-card download is no longer available.",
};

/** Fallback retry semantics used when the backend omits `recoverable`. */
const SWATCH_CARD_ERROR_RETRYABLE: Readonly<Record<string, boolean>> = {
  "permission-denied": false,
  "rpc-payload-invalid": false,
  "rpc-binary-too-large": false,
  "rpc-rate-limited": true,
  "rpc-timeout": true,
  "stack-result-unavailable": true,
  "stack-result-uncommitted": true,
  "stack-snapshot-expired": true,
  "stack-snapshot-stale": true,
  "swatch-card-capacity-exceeded": false,
  "swatch-card-entry-unknown": false,
  "swatch-card-busy": true,
  "swatch-card-export-failed": true,
  "swatch-card-download-expired": true,
};

function contractErrorMessage(code: string): string {
  return (
    SWATCH_CARD_ERROR_MESSAGES[code] ??
    "The swatch-card request could not be completed."
  );
}

/**
 * Translate an Axios/FastAPI failure into a sanitized contract error.
 *
 * - A whitelisted `detail.code` is forwarded with `retryable = detail.recoverable`.
 * - FastAPI/Pydantic validation errors arrive as a list-shaped `detail` with no
 *   `code`; they map deterministically to `rpc-payload-invalid`.
 * - Aborted requests map to `rpc-timeout`.
 * - Everything else degrades to the caller's fallback code.
 * 将后端 HTTP 失败解析为契约错误码；列表形 422 确定性映射为 rpc-payload-invalid。
 */
export function toSwatchCardHttpError(
  error: unknown,
  fallbackCode: string,
  fallbackMessage: string,
): WorkshopRpcHandlerError {
  if (error instanceof WorkshopRpcHandlerError) {
    return error;
  }
  if (
    axios.isCancel(error) ||
    (typeof error === "object" &&
      error !== null &&
      (error as { code?: unknown }).code === "ERR_CANCELED")
  ) {
    return new WorkshopRpcHandlerError(
      "rpc-timeout",
      contractErrorMessage("rpc-timeout"),
      true,
    );
  }
  const detail = (
    error as { response?: { data?: { detail?: unknown } } } | null | undefined
  )?.response?.data?.detail;
  // FastAPI/Pydantic default validation errors are list-shaped and carry no
  // contract code. Treat them as a deterministic invalid-payload response.
  if (Array.isArray(detail)) {
    return new WorkshopRpcHandlerError(
      "rpc-payload-invalid",
      contractErrorMessage("rpc-payload-invalid"),
      false,
    );
  }
  if (detail !== null && typeof detail === "object") {
    const code = (detail as { code?: unknown }).code;
    if (typeof code === "string" && SWATCH_CARD_CONTRACT_ERROR_CODES.has(code)) {
      const recoverable = (detail as { recoverable?: unknown }).recoverable;
      const retryable =
        typeof recoverable === "boolean"
          ? recoverable
          : SWATCH_CARD_ERROR_RETRYABLE[code] === true;
      return new WorkshopRpcHandlerError(
        code,
        contractErrorMessage(code),
        retryable,
      );
    }
  }
  return new WorkshopRpcHandlerError(
    fallbackCode,
    SWATCH_CARD_ERROR_MESSAGES[fallbackCode] ?? fallbackMessage,
    SWATCH_CARD_ERROR_RETRYABLE[fallbackCode] === true,
  );
}

function decodeBase64Bytes(value: unknown, field: string): ArrayBuffer {
  if (typeof value !== "string" || value.length === 0) {
    throw new Error(`Workshop stack snapshot ${field} is invalid.`);
  }
  const binary = globalThis.atob(value);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return bytes.buffer;
}

/** Wire shape: the RPC snapshot with binary fields carried as base64. */
interface WireStackSnapshot extends Omit<
  StackResultSnapshot,
  "previewImage" | "pixelMap"
> {
  previewImage:
    | {
        mimeType: "image/png";
        widthPx: number;
        heightPx: number;
        pngBase64: string;
      }
    | null;
  pixelMap:
    | {
        encoding: "uint16-le-row-major";
        widthPx: number;
        heightPx: number;
        transparentSentinel: 65535;
        indexBufferBase64: string;
      }
    | null;
}

interface WireStackResultReadResponse {
  available: boolean;
  reason?: "no-active-session" | "no-committed-preview";
  snapshot?: WireStackSnapshot;
}

/** Wire shape of the nested `{ kind, artifact }` generation envelope. */
interface WireSwatchCardArtifact {
  downloadToken: string;
  fileId: string;
  fileName: string;
  mimeType: SwatchCardMimeType;
  sizeBytes: number;
  expiresAt: string;
  cardIndex?: number | null;
  entryCount: number;
  plateWidthMm?: number | null;
  plateHeightMm?: number | null;
  totalThicknessMm?: number | null;
  warnings?: string[];
}

interface WireSwatchCardGenerateResponse {
  kind: "card" | "bundle";
  artifact: WireSwatchCardArtifact;
}

function normalizeSnapshot(wire: WireStackSnapshot): StackResultSnapshot {
  return {
    ...wire,
    previewImage:
      wire.previewImage === null
        ? null
        : {
            mimeType: "image/png",
            widthPx: wire.previewImage.widthPx,
            heightPx: wire.previewImage.heightPx,
            pngBytes: decodeBase64Bytes(
              wire.previewImage.pngBase64,
              "preview image",
            ),
          },
    pixelMap:
      wire.pixelMap === null
        ? null
        : {
            encoding: "uint16-le-row-major",
            widthPx: wire.pixelMap.widthPx,
            heightPx: wire.pixelMap.heightPx,
            transparentSentinel: 65535,
            indexBuffer: decodeBase64Bytes(
              wire.pixelMap.indexBufferBase64,
              "pixel map",
            ),
          },
  };
}

function normalizeArtifact(wire: WireSwatchCardArtifact): SwatchCardArtifact {
  if (
    typeof wire.downloadToken !== "string" ||
    wire.downloadToken.length === 0 ||
    typeof wire.fileId !== "string" ||
    wire.fileId.length === 0
  ) {
    throw new Error("Workshop swatch-card artifact is incomplete.");
  }
  return {
    fileId: wire.fileId,
    backendDownloadToken: wire.downloadToken,
    fileName: wire.fileName,
    mimeType: wire.mimeType,
    sizeBytes: wire.sizeBytes,
    expiresAt: wire.expiresAt,
    cardIndex: wire.cardIndex ?? null,
    entryCount: wire.entryCount,
    plateWidthMm: wire.plateWidthMm ?? null,
    plateHeightMm: wire.plateHeightMm ?? null,
    totalThicknessMm: wire.totalThicknessMm ?? null,
    warnings: Array.isArray(wire.warnings) ? [...wire.warnings] : [],
  };
}

/** Unwrap the nested `{ kind, artifact }` response and normalize the artifact. */
function normalizeGenerateResponse(
  data: WireSwatchCardGenerateResponse | null | undefined,
): SwatchCardArtifact {
  if (
    data === null ||
    typeof data !== "object" ||
    data.artifact === null ||
    typeof data.artifact !== "object"
  ) {
    throw new Error("Workshop swatch-card response is incomplete.");
  }
  return normalizeArtifact(data.artifact);
}

/**
 * Serialize only the contract's closed layout keys. Optional layout fields
 * are omitted when the caller did not set them so requests that predate them stay
 * byte-for-byte identical on the wire.
 * 仅序列化契约允许的布局字段；未设置的新增可选字段不落到请求体。
 */
function serializeLayout(
  layout: SwatchCardLayoutRequest,
): Record<string, unknown> {
  return {
    columns: layout.columns,
    swatchWidthMm: layout.swatchWidthMm,
    swatchHeightMm: layout.swatchHeightMm,
    gapMm: layout.gapMm,
    marginMm: layout.marginMm,
    ...(layout.spacerThickMm !== undefined
      ? { spacerThickMm: layout.spacerThickMm }
      : {}),
    includeOrientationNotch: layout.includeOrientationNotch,
    ...(layout.separateBacking !== undefined
      ? { separateBacking: layout.separateBacking }
      : {}),
    ...(layout.enableCoating !== undefined
      ? { enableCoating: layout.enableCoating }
      : {}),
    ...(layout.coatingHeightMm !== undefined
      ? { coatingHeightMm: layout.coatingHeightMm }
      : {}),
  };
}

export const swatchCardApi: SwatchCardHttpApi = {
  async readStackSnapshot(sessionId, options, signal) {
    let data: WireStackResultReadResponse;
    try {
      ({ data } = await apiClient.post<WireStackResultReadResponse>(
        "/convert/stack-snapshot",
        {
          sessionId,
          includePreviewPng: options.includePreviewPng,
          includePixelMap: options.includePixelMap,
        },
        { signal, suppressErrorTicket: true },
      ));
    } catch (error) {
      throw toSwatchCardHttpError(
        error,
        "stack-result-unavailable",
        "The committed stack snapshot could not be read.",
      );
    }
    if (data.available !== true) {
      return {
        available: false,
        reason: data.reason === "no-active-session"
          ? "no-active-session"
          : "no-committed-preview",
      };
    }
    if (data.snapshot === undefined) {
      throw new Error("Workshop stack snapshot response is incomplete.");
    }
    return { available: true, snapshot: normalizeSnapshot(data.snapshot) };
  },

  async generateCard(sessionId, backendSnapshotId, request, signal) {
    let data: WireSwatchCardGenerateResponse;
    try {
      ({ data } = await apiClient.post<WireSwatchCardGenerateResponse>(
        "/convert/swatch-card",
        {
          sessionId,
          snapshotId: backendSnapshotId,
          mode: "card",
          cardIndex: request.cardIndex,
          totalCards: request.totalCards,
          cardTitle: request.cardTitle,
          entryIds: request.entryIds,
          layout: serializeLayout(request.layout),
          useActiveConverterTarget:
            request.useActiveConverterTarget !== false,
          ...(request.printerId !== undefined
            ? { printerId: request.printerId }
            : {}),
          ...(request.slicer !== undefined ? { slicer: request.slicer } : {}),
          ...(request.nozzleSize !== undefined
            ? { nozzleSize: request.nozzleSize }
            : {}),
          ...(request.deviceProfileId !== undefined
            ? { deviceProfileId: request.deviceProfileId }
            : {}),
          ...(request.buildPlateId !== undefined
            ? { buildPlateId: request.buildPlateId }
            : {}),
          ...(request.custom3mfTemplateId !== undefined
            ? { custom3mfTemplateId: request.custom3mfTemplateId }
            : {}),
          ...(request.enableWipeTowerAutoPlacement !== undefined
            ? {
                enableWipeTowerAutoPlacement:
                  request.enableWipeTowerAutoPlacement,
              }
            : {}),
        },
        { signal, suppressErrorTicket: true },
      ));
    } catch (error) {
      throw toSwatchCardHttpError(
        error,
        "swatch-card-export-failed",
        "The swatch card could not be generated.",
      );
    }
    return normalizeGenerateResponse(data);
  },

  async generateBundle(sessionId, backendSnapshotId, request, signal) {
    let data: WireSwatchCardGenerateResponse;
    try {
      ({ data } = await apiClient.post<WireSwatchCardGenerateResponse>(
        "/convert/swatch-card",
        {
          sessionId,
          snapshotId: backendSnapshotId,
          mode: "bundle",
          bundleTitle: request.bundleTitle,
          cardDownloadTokens: request.cardDownloadTokens,
        },
        { signal, suppressErrorTicket: true },
      ));
    } catch (error) {
      throw toSwatchCardHttpError(
        error,
        "swatch-card-export-failed",
        "The swatch card bundle could not be generated.",
      );
    }
    return normalizeGenerateResponse(data);
  },
};
