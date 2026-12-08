import axios from "axios";
import { FILE_PROXY_TRANSPORT_ERROR_HEADER } from "../../devServerConfig";
import { createAsyncJobAdapter } from "./asyncJobAdapter";
import { createRequestRetryAdapter } from "./requestRetryAdapter";
import { postClientLog, summarizeErrorForLog } from "../utils/clientLog";
import { useActionHistoryStore } from "../stores/actionHistoryStore";
import { isTicketWorthyApiError, useErrorTicketPromptStore } from "../stores/errorTicketPromptStore";
import { extractApiErrorMeta, getResponseHeaderValue, isRecord, readableApiErrorMessage } from "./errorDetails";

export { apiErrorToVisibleMessage, apiStatusCodeToVisibleMessage, extractApiErrorMeta } from "./errorDetails";
export type { ConverterErrorMeta } from "./errorDetails";
import { rememberFeedbackSource } from "../utils/sourceFileOrigins";

export interface ApiRequestOptions {
  suppressClientLog?: boolean;
  suppressErrorTicket?: boolean;
}

declare module "axios" {
  interface AxiosRequestConfig {
    suppressClientLog?: boolean;
    suppressErrorTicket?: boolean;
  }
}

/**
 * Axios 实例，统一管理 API 请求基础配置。
 *
 * 注意：不设置默认 Content-Type header。
 * - 发送 JSON 时 axios 自动设置 application/json
 * - 发送 FormData 时 axios 自动设置 multipart/form-data 并附加 boundary
 * - 手动设置默认 Content-Type 会阻止 FormData 的 boundary 自动生成，导致后端 422
 */
const apiClient = axios.create({
  baseURL: import.meta.env.VITE_API_BASE_URL || "/api",
  timeout: 3_600_000,
});

// Preview/generate use polling. Independent image processing, catalog reads,
// and identified batch edits can recover once from an interrupted request.
apiClient.defaults.adapter = createAsyncJobAdapter(
  createRequestRetryAdapter(axios.getAdapter(axios.defaults.adapter)),
);

function isHttpUrl(value: string): boolean {
  return /^https?:\/\//i.test(value);
}

function joinUrl(base: string, path: string): string {
  return `${base.replace(/\/+$/, "")}/${path.replace(/^\/+/, "")}`;
}

export function buildApiResourceUrl(relativePath: string): string {
  const base = apiClient.defaults.baseURL ?? "";
  if (!relativePath) return base;
  if (isHttpUrl(relativePath)) return relativePath;

  const normalizedPath = relativePath.startsWith("/")
    ? relativePath
    : `/${relativePath}`;
  if (!base) return normalizedPath;

  const normalizedBase = base.replace(/\/+$/, "");
  const baseIsAbsolute = isHttpUrl(normalizedBase);

  if (normalizedPath.startsWith("/api/")) {
    if (!baseIsAbsolute && normalizedBase === "/api") {
      return normalizedPath;
    }
    if (baseIsAbsolute) {
      try {
        const parsedBase = new URL(normalizedBase);
        const pathPrefixMatch = parsedBase.pathname.match(/^(.*)\/api$/);
        const pathPrefixRaw = pathPrefixMatch?.[1] ?? "";
        const pathPrefix = pathPrefixRaw === "/" ? "" : pathPrefixRaw.replace(/\/+$/, "");
        return `${parsedBase.origin}${pathPrefix}${normalizedPath}`;
      } catch {
        return normalizedPath;
      }
    }
  }

  return joinUrl(normalizedBase, normalizedPath);
}

function summarizeApiErrorData(data: unknown, statusCode: number | null = null): unknown {
  void statusCode;
  return data ?? null;
}

function recordApiFailure({
  method,
  url,
  statusCode,
  requestId,
  responseDetailForLog,
  error,
  readableMessage,
  suppressErrorTicket = false,
}: {
  method: string | null;
  url: string | null;
  statusCode: number | null;
  requestId: string | null;
  responseDetailForLog: unknown;
  error: unknown;
  readableMessage: string;
  suppressErrorTicket?: boolean;
}): void {
  const { code, recoverable } = extractApiErrorMeta(error);
  const proxySetupFailed = code === "material_registry_proxy" || code === "lut_registry_proxy";
  postClientLog("api: request failed", {
    scope: "api",
    phase: "request-failed",
    method: proxySetupFailed ? "warn" : "error",
    dedupeMs: 500,
    details: {
      method,
      url,
      status_code: statusCode,
      request_id: requestId,
      response_detail: responseDetailForLog,
      ...summarizeErrorForLog(error),
      error,
      error_message: readableMessage,
    },
  });
  // Mirror the failure into the action history bundle so a bug report
  // submitted minutes later still sees the recent 4xx/5xx context.
  // 同步写入操作历史，便于后续提交 Bug 报告时仍能带上最近的 API 错误。
  if (typeof statusCode === "number" && statusCode >= 400) {
    try {
      useActionHistoryStore.getState().pushAction({
        action_type: "api_error",
        error: {
          status_code: statusCode,
          path: typeof url === "string" ? url : String(url ?? ""),
          ...(requestId ? { request_id: requestId } : {}),
          error_message: readableMessage,
        },
      });
    } catch {
      // Action history must never propagate failure into the HTTP layer.
      // 即便历史记录失败，也不得影响 HTTP 调用链。
    }
  }
  // Keep recoverable failures in history without interrupting the current operation.
  if (!suppressErrorTicket && isTicketWorthyApiError(statusCode, url, recoverable)) {
    useErrorTicketPromptStore.getState().reportApiError({
      statusCode,
      path: url,
      requestId,
      recoverable,
      message: readableMessage,
    });
  }
}

async function readResourceErrorData(response: Response): Promise<unknown> {
  const contentType = getResponseHeaderValue(response.headers, "content-type");
  if (contentType?.toLowerCase().includes("json")) {
    try {
      return await response.json();
    } catch {
      return null;
    }
  }

  try {
    const text = await response.text();
    return text.trim() ? text.trim() : null;
  } catch {
    return null;
  }
}

function buildResourceDownloadError(
  url: string,
  response: Response,
  data: unknown,
): Error {
  const statusCode =
    typeof response.status === "number" ? response.status : null;
  const requestId = getResponseHeaderValue(response.headers, "x-request-id");
  const readableMessage = readableApiErrorMessage(
    data,
    statusCode,
    new Error(`Resource download failed: ${url}`),
    requestId,
  );
  const responseData = data;
  const error = new Error(readableMessage) as Error & {
    response?: {
      status: number | null;
      data: unknown;
      headers: Headers;
    };
  };
  error.response = {
    status: statusCode,
    data: responseData,
    headers: response.headers,
  };
  recordApiFailure({
    method: "GET",
    url,
    statusCode,
    requestId,
    responseDetailForLog: summarizeApiErrorData(data, statusCode),
    error,
    readableMessage,
  });
  return error;
}

function buildResourceNetworkError(
  url: string,
  cause: unknown,
): Error {
  const readableMessage = readableApiErrorMessage(null, null, cause);
  const responseData = { detail: readableMessage, url };
  const error = new Error(readableMessage, { cause }) as Error & {
    response?: {
      status: number | null;
      data: unknown;
      headers: Headers;
    };
  };
  error.response = {
    status: null,
    data: responseData,
    headers: new Headers(),
  };
  recordApiFailure({
    method: "GET",
    url,
    statusCode: null,
    requestId: null,
    responseDetailForLog: responseData,
    error,
    readableMessage,
  });
  return error;
}

function isInterruptedResourceTransfer(error: unknown, url: string, init?: RequestInit): boolean {
  if (!isRecord(error)) return false;
  if (error.name === "NetworkError") return true;
  if (error.name !== "TypeError") return false;
  // Fetch uses TypeError for both network failures and invalid request options.
  // Validate the GET without sending it or relying on engine-specific error text.
  try {
    const base = globalThis.document?.baseURI ?? globalThis.location?.href;
    new Request(new URL(url, base), init);
    return true;
  } catch {
    return false;
  }
}

function isFileProxyTransportError(response: Response, url: string): boolean {
  if (response.status !== 502 || getResponseHeaderValue(response.headers, FILE_PROXY_TRANSPORT_ERROR_HEADER) !== "1") {
    return false;
  }
  // The public URL can include a reverse-proxy prefix before /api/files/.
  const resource = new URL(response.url || url, globalThis.document?.baseURI ?? "http://localhost");
  return resource.pathname.includes("/api/files/");
}

export async function downloadResourceBlob(
  url: string,
  init?: RequestInit,
): Promise<Blob> {
  const isDownloadGet = (init?.method ?? "GET").toUpperCase() === "GET" && init?.body == null;
  let canRetry = isDownloadGet;
  let response: Response;
  for (;;) {
    init?.signal?.throwIfAborted();
    try {
      response = await fetch(url, init);
      if (isDownloadGet && isFileProxyTransportError(response, url)) {
        throw new DOMException("The development proxy lost its connection to the file server.", "NetworkError");
      }
      if (resourceResponseFailed(response)) break;
      // Receiving headers does not guarantee the complete file arrived.
      return await response.blob();
    } catch (error) {
      init?.signal?.throwIfAborted();
      if (isRecord(error) && error.name === "AbortError") throw error;
      if (canRetry && isInterruptedResourceTransfer(error, url, init)) {
        canRetry = false;
        continue;
      }
      throw buildResourceNetworkError(url, error);
    }
  }
  const data = await readResourceErrorData(response);
  init?.signal?.throwIfAborted();
  throw buildResourceDownloadError(url, response, data);
}

function resourceResponseFailed(response: Response): boolean {
  return response.ok === false ||
    (typeof response.ok !== "boolean" &&
      typeof response.status === "number" &&
      response.status >= 400);
}

export async function assertResourceDownloadAvailable(
  url: string,
  init?: RequestInit,
): Promise<void> {
  const headers = new Headers(init?.headers);
  if (!headers.has("Range")) {
    headers.set("Range", "bytes=0-0");
  }
  let response: Response;
  try {
    response = await fetch(url, {
      ...init,
      headers,
    });
  } catch (error) {
    throw buildResourceNetworkError(url, error);
  }
  if (resourceResponseFailed(response)) {
    const data = await readResourceErrorData(response);
    throw buildResourceDownloadError(url, response, data);
  }
  try {
    await response.body?.cancel();
  } catch {
    // The validation request only needs headers/status. Ignore body cleanup failures.
  }
}

apiClient.interceptors.request.use((config) => {
  if (config.data instanceof FormData && !config.url?.includes("/feedback/")) {
    for (const value of config.data.values()) {
      if (typeof File !== "undefined" && value instanceof File) rememberFeedbackSource(value);
    }
  }
  return config;
});

async function decodeBinaryErrorData(data: unknown): Promise<unknown> {
  const isBlob = typeof Blob !== "undefined" && data instanceof Blob;
  const isBuffer = Object.prototype.toString.call(data) === "[object ArrayBuffer]";
  if (!isBlob && !isBuffer) return data;
  // This bound applies only to an error description, never a downloaded asset.
  if ((isBlob ? data.size : (data as ArrayBuffer).byteLength) > 1024 * 1024) return null;
  try {
    const text = isBlob ? await data.text() : new TextDecoder("utf-8", { fatal: true }).decode(data as ArrayBuffer);
    if (!text.trim()) return null;
    try { return JSON.parse(text); }
    catch { return text.trim(); }
  } catch {
    return null;
  }
}

apiClient.interceptors.response.use(
  (response) => response,
  async (error) => {
    if (axios.isCancel(error) || error?.code === "ERR_CANCELED") {
      return Promise.reject(error);
    }
    const response = error?.response;
    if (response) response.data = await decodeBinaryErrorData(response.data);
    const config = error?.config;
    const suppressClientLog = config?.suppressClientLog === true;
    const method =
      typeof config?.method === "string" ? config.method.toUpperCase() : null;
    const url = config?.url ?? null;
    const statusCode: number | null = response?.status ?? null;
    const requestId = getResponseHeaderValue(response?.headers, "x-request-id");
    const readableMessage = readableApiErrorMessage(
      response?.data,
      statusCode,
      error,
      requestId,
    );
    const responseDetailForLog = summarizeApiErrorData(
      response?.data,
      statusCode,
    );
    if (!suppressClientLog) {
      recordApiFailure({
        method,
        url,
        statusCode,
        requestId,
        responseDetailForLog,
        error,
        readableMessage,
        suppressErrorTicket: config?.suppressErrorTicket === true,
      });
    }
    if (error && typeof error === "object") {
      try {
        (error as { message?: string }).message = readableMessage;
      } catch {
        // Preserve the original error object if a runtime marks message read-only.
      }
    }
    return Promise.reject(error);
  },
);

export default apiClient;
