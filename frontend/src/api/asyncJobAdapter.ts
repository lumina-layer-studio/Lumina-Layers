/**
 * Axios adapter that survives reverse-proxy timeouts on long requests.
 * 让耗时请求在反向代理（Lucky、nginx、Cloudflare 等）后面也不会 504。
 *
 * Preview and generation requests carry `X-Lumina-Async: 1`. The backend answers normally if
 * the work finishes within ~10 s; otherwise it replies 202 with a job id and
 * this adapter polls `GET /jobs/{id}` (each poll is held open ≤10 s) until the
 * original response is available. The caller, interceptors and error handling
 * see one ordinary response, exactly as if the request had been synchronous.
 */
import axios, {
  AxiosError,
  AxiosHeaders,
  type AxiosAdapter,
  type AxiosHeaderValue,
  type AxiosResponse,
  type InternalAxiosRequestConfig,
} from "axios";

export const ASYNC_REQUEST_HEADER = "X-Lumina-Async";
const ASYNC_PATHS = new Set(["/convert/preview", "/convert/generate"]);
const MAX_CONSECUTIVE_POLL_FAILURES = 5;

type ResponseHeaders = AxiosHeaders | Record<string, AxiosHeaderValue>;

function sleep(ms: number, signal?: AbortSignal | null): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener?.("abort", onAbort);
      resolve();
    }, ms);
    function onAbort() {
      clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    }
    signal?.addEventListener?.("abort", onAbort, { once: true });
  });
}

function wantsAsync(config: InternalAxiosRequestConfig): boolean {
  const method = (config.method ?? "get").toLowerCase();
  if (config.responseType === "stream" || !["post", "put", "patch", "delete"].includes(method)) return false;
  const optIn = config.headers.get(ASYNC_REQUEST_HEADER);
  return optIn === "1" || optIn === "true"
    || (method === "post" && ASYNC_PATHS.has(config.url ?? ""));
}

function pendingJobFrom(response: AxiosResponse): { id: string; originRequestId: string | null } | null {
  if (response.status !== 202) return null;
  const headers = AxiosHeaders.from(response.headers as ResponseHeaders);
  const idHeader = headers.get("x-lumina-job");
  const originHeader = headers.get("x-request-id");
  // The JSON body carries both IDs for clients that cannot read the headers.
  let data: unknown = response.data;
  if (typeof data === "string") {
    try {
      data = JSON.parse(data);
    } catch {
      data = null;
    }
  }
  const payload = data && typeof data === "object"
    ? data as { job_id?: unknown; origin_request_id?: unknown } : null;
  const id = typeof idHeader === "string" && idHeader ? idHeader : payload?.job_id;
  if (typeof id !== "string" || !id) return null;
  const origin = payload?.origin_request_id;
  return {
    id,
    originRequestId: typeof origin === "string" && origin
      ? origin : typeof originHeader === "string" && originHeader ? originHeader : null,
  };
}

function jobConfig(
  config: InternalAxiosRequestConfig,
  jobId: string,
  method: "get" | "delete",
): InternalAxiosRequestConfig {
  return {
    ...config,
    method,
    url: `/jobs/${encodeURIComponent(jobId)}`,
    data: undefined,
    params: undefined,
    // The cleanup request must outlive the request that the user just aborted.
    signal: method === "delete" ? undefined : config.signal,
    cancelToken: method === "delete" ? undefined : config.cancelToken,
    headers: new AxiosHeaders({ Accept: "application/json, text/plain, */*" }),
    onUploadProgress: undefined,
    onDownloadProgress: method === "get" ? config.onDownloadProgress : undefined,
    timeout: 60_000,
    validateStatus: () => true,
  };
}

function isCancel(error: unknown): boolean {
  return (
    axios.isCancel(error) ||
    (error instanceof DOMException && error.name === "AbortError") ||
    (error as { code?: string } | null)?.code === "ERR_CANCELED"
  );
}

/** Settle like axios would for the *original* request config. */
function settle(
  config: InternalAxiosRequestConfig,
  response: AxiosResponse,
): AxiosResponse {
  const finalResponse: AxiosResponse = { ...response, config };
  const validate = config.validateStatus;
  if (!validate || validate(finalResponse.status)) return finalResponse;
  throw new AxiosError(
    `Request failed with status code ${finalResponse.status}`,
    finalResponse.status >= 500 ? AxiosError.ERR_BAD_RESPONSE : AxiosError.ERR_BAD_REQUEST,
    config,
    finalResponse.request,
    finalResponse,
  );
}

export function createAsyncJobAdapter(baseAdapter: AxiosAdapter): AxiosAdapter {
  return async (config) => {
    if (!wantsAsync(config)) return baseAdapter(config);

    config.headers.set(ASYNC_REQUEST_HEADER, "1");
    const first = await baseAdapter({ ...config, validateStatus: () => true });
    const job = pendingJobFrom(first);
    if (!job) return settle(config, first);

    const signal = config.signal as AbortSignal | undefined;
    const cancelJob = () => {
      void baseAdapter(jobConfig(config, job.id, "delete")).catch(() => undefined);
    };
    let failures = 0;
    for (;;) {
      if (signal?.aborted) {
        cancelJob();
        throw new axios.CanceledError(undefined, undefined, config);
      }
      let poll: AxiosResponse;
      try {
        poll = await baseAdapter(jobConfig(config, job.id, "get"));
      } catch (error) {
        if (isCancel(error) || signal?.aborted) {
          cancelJob();
          throw new axios.CanceledError(undefined, undefined, config);
        }
        // A dropped poll (Wi-Fi blip, proxy restart) is retried; the job keeps running.
        failures += 1;
        if (failures >= MAX_CONSECUTIVE_POLL_FAILURES) throw error;
        try {
          await sleep(1_000 * failures, signal);
        } catch {
          cancelJob();
          throw new axios.CanceledError(undefined, undefined, config);
        }
        continue;
      }
      if (pendingJobFrom(poll)?.id === job.id) {
        failures = 0;
        continue; // still running; the server already held this poll open
      }
      if (poll.status >= 502 && poll.status <= 504 &&
          (!job.originRequestId || AxiosHeaders.from(poll.headers as ResponseHeaders).get("x-request-id") !== job.originRequestId)) {
        // Proxy hiccup on the poll itself; try again.
        failures += 1;
        if (failures >= MAX_CONSECUTIVE_POLL_FAILURES) return settle(config, poll);
        await sleep(1_000 * failures, signal).catch(() => undefined);
        continue;
      }
      return settle(config, poll);
    }
  };
}
