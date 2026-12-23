/**
 * Host HTTP client for the committed converter stack snapshot.
 *
 * The backend mirrors the frozen Workshop RPC schema in its JSON body.
 * ArrayBuffers travel as base64 strings on the wire and are decoded here so
 * the host can hand the module real structured-cloneable ArrayBuffers. No
 * `session_id`, `/api/files/...` URL, or disk path ever leaves this module
 * except as an opaque host-minted token in `stackResultBridge.ts`.
 * 宿主内部 HTTP 客户端：后端返回的二进制以 base64 承载，这里解码为 ArrayBuffer。
 */

import axios from "axios";

import { WorkshopRpcHandlerError } from "../workshop/runtime/rpcHost";
import {
  WORKSHOP_STACK_RESULT_BINARY_MAX_BYTES,
  isStackImageDimensionPx,
  readPngDimensions,
} from "../workshop/runtime/payloadValidation";
import apiClient from "./client";

export type StackFilamentRole = "color" | "backing" | "virtual";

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

/**
 * Optional pre-quantization source PNG aligned to the committed stack grid.
 * Only present on an opt-in read when a verifiably aligned source exists;
 * carries a plain ArrayBuffer and never any wire base64, alias or null.
 * 可选的已对齐未量化源图；仅在显式请求且校验通过时携带纯普通 ArrayBuffer。
 */
export interface StackSourceImagePayload {
  mimeType: "image/png";
  widthPx: number;
  heightPx: number;
  pngBuffer: ArrayBuffer;
}

/**
 * Committed stack snapshot handed to a module. The optional live UI hints are
 * injected by `stackResultBridge.ts` after the read passes its revision and
 * lifecycle checks; they never travel over HTTP.
 * 可选实时提示由宿主桥在读取通过版本与代次校验后注入，绝不经过 HTTP。
 */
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
  enableCoating?: boolean;
  coatingHeightMm?: number | null;
  activeNozzleSizeMm?: number | null;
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
  /** Omitted unless explicitly requested and a verifiably aligned source exists. */
  sourceImage?: StackSourceImagePayload;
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
  /** Opt-in only; omitted or false adds no key to the HTTP request body. */
  includeSourceImage?: boolean;
}

export interface StackResultHttpApi {
  readStackSnapshot(
    sessionId: string,
    options: StackResultReadOptions,
    signal: AbortSignal,
  ): Promise<StackResultReadResult>;
}

/**
 * The 11 error codes enumerated by the frozen RPC schema. Backend
 * `detail.code` values outside this set are never forwarded to the sandbox so
 * a compromised or drifting backend cannot inject arbitrary codes.
 * 冻结 RPC 契约中的 11 个错误码白名单；集合外的码一律降级。
 */
export const STACK_RESULT_CONTRACT_ERROR_CODES: ReadonlySet<string> = new Set([
  "permission-denied",
  "rpc-payload-invalid",
  "rpc-binary-too-large",
  "rpc-rate-limited",
  "rpc-timeout",
  "stack-result-unavailable",
  "stack-result-uncommitted",
  "stack-snapshot-expired",
  "stack-snapshot-stale",
  "stack-result-capacity-exceeded",
  "file-download-failed",
]);

/**
 * Sanitized, fixed English guidance per contract code. Backend `message`
 * strings are intentionally ignored so no local path or stack can cross the
 * sandbox boundary.
 * 每个契约码使用固定脱敏文案，绝不转发后端原始消息。
 */
const STACK_RESULT_ERROR_MESSAGES: Readonly<Record<string, string>> = {
  "permission-denied":
    "The active converter session is not authorized for this operation.",
  "rpc-payload-invalid": "The stack-result request payload is invalid.",
  "rpc-binary-too-large":
    "The stack result exceeded the supported binary budget.",
  "rpc-rate-limited": "Too many file downloads are active; retry shortly.",
  "rpc-timeout": "The stack-result request timed out.",
  "stack-result-unavailable":
    "The committed stack snapshot is no longer available.",
  "stack-result-uncommitted":
    "Finish the current converter edit before reading stack results.",
  "stack-snapshot-expired": "The committed stack snapshot has expired.",
  "stack-snapshot-stale":
    "The converter content changed after this snapshot was read.",
  "stack-result-capacity-exceeded":
    "The stack result exceeds the supported color capacity.",
  "file-download-failed": "The file could not be saved to this device.",
};

/** Fallback retry semantics used when the backend omits `recoverable`. */
const STACK_RESULT_ERROR_RETRYABLE: Readonly<Record<string, boolean>> = {
  "permission-denied": false,
  "rpc-payload-invalid": false,
  "rpc-binary-too-large": false,
  "rpc-rate-limited": true,
  "rpc-timeout": true,
  "stack-result-unavailable": true,
  "stack-result-uncommitted": true,
  "stack-snapshot-expired": true,
  "stack-snapshot-stale": true,
  "stack-result-capacity-exceeded": false,
  "file-download-failed": false,
};

function contractErrorMessage(code: string): string {
  return (
    STACK_RESULT_ERROR_MESSAGES[code] ??
    "The stack-result request could not be completed."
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
export function toStackResultHttpError(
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
    if (typeof code === "string" && STACK_RESULT_CONTRACT_ERROR_CODES.has(code)) {
      const recoverable = (detail as { recoverable?: unknown }).recoverable;
      const retryable =
        typeof recoverable === "boolean"
          ? recoverable
          : STACK_RESULT_ERROR_RETRYABLE[code] === true;
      return new WorkshopRpcHandlerError(
        code,
        contractErrorMessage(code),
        retryable,
      );
    }
  }
  return new WorkshopRpcHandlerError(
    fallbackCode,
    STACK_RESULT_ERROR_MESSAGES[fallbackCode] ?? fallbackMessage,
    STACK_RESULT_ERROR_RETRYABLE[fallbackCode] === true,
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

const STACK_SOURCE_IMAGE_KEYS = [
  "mimeType",
  "widthPx",
  "heightPx",
  "pngBase64",
] as const;
const STACK_SOURCE_IMAGE_MAX_BASE64_LENGTH =
  Math.ceil(WORKSHOP_STACK_RESULT_BINARY_MAX_BYTES / 3) * 4;
const STANDARD_PADDED_BASE64 =
  /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/;

function invalidStackSourceImage(): never {
  throw new WorkshopRpcHandlerError(
    "rpc-payload-invalid",
    contractErrorMessage("rpc-payload-invalid"),
    false,
  );
}

function stackBinaryTooLarge(): never {
  throw new WorkshopRpcHandlerError(
    "rpc-binary-too-large",
    contractErrorMessage("rpc-binary-too-large"),
    false,
  );
}

/** Wire shape: the RPC snapshot with binary fields carried as base64. */
interface WireStackSnapshot extends Omit<
  StackResultSnapshot,
  "previewImage" | "pixelMap" | "sourceImage"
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
  sourceImage?: unknown;
}

interface WireStackResultReadResponse {
  available: boolean;
  reason?: "no-active-session" | "no-committed-preview";
  snapshot?: WireStackSnapshot;
}

/**
 * Decode an opt-in source PNG base64 string. The decoded byte length is
 * estimated from padding and checked against the remaining aggregate binary
 * budget before any allocation; the string must be standard padded base64.
 * 源图按填充预估解码长度并预检剩余预算后再分配，仅接受标准带填充 base64。
 */
function decodeSourceImageBase64(
  value: unknown,
  remainingBytes: number,
): ArrayBuffer {
  if (typeof value !== "string" || value.length < 4) {
    return invalidStackSourceImage();
  }
  if (value.length > STACK_SOURCE_IMAGE_MAX_BASE64_LENGTH) {
    return stackBinaryTooLarge();
  }
  if (value.length % 4 !== 0) {
    return invalidStackSourceImage();
  }
  const padding = value.endsWith("==") ? 2 : value.endsWith("=") ? 1 : 0;
  const decodedLength = (value.length / 4) * 3 - padding;
  if (decodedLength > remainingBytes) {
    return stackBinaryTooLarge();
  }
  if (
    decodedLength < 1 ||
    !STANDARD_PADDED_BASE64.test(value)
  ) {
    return invalidStackSourceImage();
  }
  let binary: string;
  try {
    binary = globalThis.atob(value);
  } catch {
    return invalidStackSourceImage();
  }
  if (binary.length !== decodedLength) {
    return invalidStackSourceImage();
  }
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return bytes.buffer;
}

function normalizeSourceImage(
  value: unknown,
  dimensions: unknown,
  pixelMap: StackPixelOwnershipMap | null,
  remainingBytes: number,
): StackSourceImagePayload {
  if (
    value === null ||
    typeof value !== "object" ||
    Array.isArray(value) ||
    Object.getPrototypeOf(value) !== Object.prototype
  ) {
    return invalidStackSourceImage();
  }
  const record = value as Record<string, unknown>;
  const keys = Object.keys(record);
  if (
    keys.length !== STACK_SOURCE_IMAGE_KEYS.length ||
    !STACK_SOURCE_IMAGE_KEYS.every((key) => keys.includes(key))
  ) {
    return invalidStackSourceImage();
  }
  const { mimeType, widthPx, heightPx } = record;
  if (
    mimeType !== "image/png" ||
    !isStackImageDimensionPx(widthPx) ||
    !isStackImageDimensionPx(heightPx)
  ) {
    return invalidStackSourceImage();
  }
  if (
    dimensions === null ||
    typeof dimensions !== "object" ||
    (dimensions as { imageWidthPx?: unknown }).imageWidthPx !== widthPx ||
    (dimensions as { imageHeightPx?: unknown }).imageHeightPx !== heightPx
  ) {
    return invalidStackSourceImage();
  }
  if (
    pixelMap !== null &&
    (pixelMap.widthPx !== widthPx || pixelMap.heightPx !== heightPx)
  ) {
    return invalidStackSourceImage();
  }
  const pngBuffer = decodeSourceImageBase64(record.pngBase64, remainingBytes);
  const png = readPngDimensions(pngBuffer);
  if (png === null || png.widthPx !== widthPx || png.heightPx !== heightPx) {
    return invalidStackSourceImage();
  }
  return { mimeType: "image/png", widthPx, heightPx, pngBuffer };
}

function normalizeSnapshot(
  wire: WireStackSnapshot,
  includeSourceImage: boolean,
): StackResultSnapshot {
  const previewImage: StackPreviewImagePayload | null =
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
        };
  const pixelMap: StackPixelOwnershipMap | null =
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
        };
  // Strip any wire-only source image before spreading so an unsolicited or
  // unrequested source image can never bypass whitelist reconstruction.
  const { sourceImage: wireSourceImage, ...wireBase } = wire;
  const snapshot: StackResultSnapshot = {
    ...wireBase,
    previewImage,
    pixelMap,
  };
  if (includeSourceImage && wireSourceImage !== undefined) {
    const remainingBytes =
      WORKSHOP_STACK_RESULT_BINARY_MAX_BYTES -
      (previewImage?.pngBytes.byteLength ?? 0) -
      (pixelMap?.indexBuffer.byteLength ?? 0);
    snapshot.sourceImage = normalizeSourceImage(
      wireSourceImage,
      wire.dimensions,
      pixelMap,
      remainingBytes,
    );
  }
  return snapshot;
}

/**
 * An older backend rejects the unknown includeSourceImage key with a
 * field-specific 422 whose validation detail points exclusively at that
 * extra field. Any other 422, status or error shape must not trigger retry.
 * 仅当 422 校验明细全部指向 includeSourceImage 未知字段时才视为旧后端降级信号。
 */
function isLegacyIncludeSourceImageUnprocessable(error: unknown): boolean {
  const response = (
    error as
      | {
          response?: { status?: unknown; data?: { detail?: unknown } };
        }
      | null
      | undefined
  )?.response;
  if (response?.status !== 422) {
    return false;
  }
  const detail = response.data?.detail;
  if (!Array.isArray(detail) || detail.length === 0) {
    return false;
  }
  for (const item of detail) {
    if (item === null || typeof item !== "object" || Array.isArray(item)) {
      return false;
    }
    const entry = item as { loc?: unknown; type?: unknown; msg?: unknown };
    const loc = entry.loc;
    if (
      !Array.isArray(loc) ||
      loc.length < 2 ||
      loc[0] !== "body" ||
      loc[loc.length - 1] !== "includeSourceImage"
    ) {
      return false;
    }
    const isExtraField =
      entry.type === "extra_forbidden" ||
      entry.type === "value_error.extra" ||
      (typeof entry.msg === "string" &&
        /extra/i.test(entry.msg) &&
        /permit|forbidden|unexpected|unknown/i.test(entry.msg));
    if (!isExtraField) {
      return false;
    }
  }
  return true;
}

export const stackResultApi: StackResultHttpApi = {
  async readStackSnapshot(sessionId, options, signal) {
    const includeSourceImage = options.includeSourceImage === true;
    const requestBody: {
      sessionId: string;
      includePreviewPng: boolean;
      includePixelMap: boolean;
      includeSourceImage?: true;
    } = {
      sessionId,
      includePreviewPng: options.includePreviewPng,
      includePixelMap: options.includePixelMap,
    };
    if (includeSourceImage) {
      requestBody.includeSourceImage = true;
    }
    const postSnapshot = (body: typeof requestBody) =>
      apiClient.post<WireStackResultReadResponse>(
        "/convert/stack-snapshot",
        body,
        { signal, suppressErrorTicket: true },
      );
    let data: WireStackResultReadResponse;
    try {
      ({ data } = await postSnapshot(requestBody));
    } catch (error) {
      if (includeSourceImage && isLegacyIncludeSourceImageUnprocessable(error)) {
        // The old backend answered the field-specific 422; retry exactly once
        // without the new key and otherwise leave the request unchanged.
        const { includeSourceImage: _omitted, ...legacyBody } = requestBody;
        try {
          ({ data } = await postSnapshot(legacyBody));
        } catch (retryError) {
          throw toStackResultHttpError(
            retryError,
            "stack-result-unavailable",
            "The committed stack snapshot could not be read.",
          );
        }
      } else {
        throw toStackResultHttpError(
          error,
          "stack-result-unavailable",
          "The committed stack snapshot could not be read.",
        );
      }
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
    return {
      available: true,
      snapshot: normalizeSnapshot(data.snapshot, includeSourceImage),
    };
  },
};
