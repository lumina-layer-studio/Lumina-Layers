import axios, { type AxiosAdapter, type InternalAxiosRequestConfig } from "axios";
import { isRecord } from "./errorDetails";
import { retryAsync } from "../utils/retryAsync";

const CATALOG_PATHS = new Set([
  "/system/printers",
  "/system/slicers",
  "/system/3mf-templates",
  "/extractor/gradient-card-materials",
  "/slicer/detect",
  "/lut/catalog",
]);
const SELECTION_DOCUMENT_PATH = /^\/convert\/selection\/[^/?#]+$/;
const STATELESS_IMAGE_PATHS = new Set(["/convert/crop", "/convert/auto-detect-colors"]);

function hasBatchCommitIdentity(config: InternalAxiosRequestConfig): boolean {
  if (config.method?.toLowerCase() !== "post" || config.url !== "/convert/replace-colors-batch") return false;
  try {
    const data = typeof config.data === "string" ? JSON.parse(config.data) : config.data;
    return typeof data?.session_id === "string" && data.session_id.trim().length > 0
      && typeof data?.operation_id === "string" && data.operation_id.trim().length > 0;
  } catch {
    return false;
  }
}

const TRANSIENT_UPSTREAM_STATUSES = new Set([502, 503, 504]);
const TRANSIENT_NETWORK_CODES = new Set(["ERR_NETWORK", "ECONNRESET", "ECONNABORTED", "ETIMEDOUT"]);

export function isTransientWarmupError(error: unknown): boolean {
  if (!isRecord(error) || axios.isCancel(error) || error.name === "AbortError" || error.code === "ERR_CANCELED") {
    return false;
  }
  if (isRecord(error.response) && typeof error.response.status === "number") {
    return TRANSIENT_UPSTREAM_STATUSES.has(error.response.status);
  }
  return (typeof error.code === "string" && TRANSIENT_NETWORK_CODES.has(error.code))
    || (typeof error.message === "string" && /\bEOF\b|failed to fetch|network error/i.test(error.message));
}

function isInterruptedRequest(error: unknown, readOnly: boolean): boolean {
  if (!axios.isAxiosError(error) || axios.isCancel(error)) return false;
  if (error.response) {
    const headers = new Map(Object.entries(error.response.headers)
      .map(([name, value]) => [name.toLowerCase(), value]));
    if (headers.has("retry-after")) return false;
    // Vite returns an empty text/plain 500 when its backend connection drops.
    // Application errors retain their JSON body / request id and are not retried.
    const emptyProxyFailure = readOnly && error.response.status === 500
      && error.response.data === "" && !headers.has("x-request-id")
      && String(headers.get("content-type") ?? "").toLowerCase().startsWith("text/plain");
    return emptyProxyFailure || TRANSIENT_UPSTREAM_STATUSES.has(error.response.status);
  }
  return TRANSIENT_NETWORK_CODES.has(error.code ?? "");
}

export function createRequestRetryAdapter(baseAdapter: AxiosAdapter): AxiosAdapter {
  return (config) => {
    const method = config.method?.toLowerCase() ?? "get";
    const path = config.url ?? "";
    const readOnly = method === "get" && (CATALOG_PATHS.has(path) || SELECTION_DOCUMENT_PATH.test(path));
    const canRetry = readOnly
      || (method === "post" && STATELESS_IMAGE_PATHS.has(path))
      || hasBatchCommitIdentity(config);
    if (!canRetry) return baseAdapter(config);
    // Catalog reads, selection reads and independent image processing are safe to repeat.
    // Batch edits retain the exact body/operation id; the backend rejects a
    // duplicate commit with 409 for the store's existing receipt reconciliation.
    return retryAsync(() => {
      config.cancelToken?.throwIfRequested();
      if (config.signal?.aborted) throw new axios.CanceledError(undefined, config);
      return baseAdapter(config);
    }, { attempts: 2, delayMs: 500, shouldRetry: (error) => isInterruptedRequest(error, readOnly) });
  };
}
