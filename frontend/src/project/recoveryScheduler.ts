import { isRecord } from "../api/errorDetails";

export function isRecoveryRetryable(error: unknown): boolean {
  if (!isRecord(error)) return true;
  if (["QuotaExceededError", "DataCloneError", "ProjectArchiveError"].includes(String(error.name))) return false;
  const response = isRecord(error.response) ? error.response : null;
  const data = isRecord(response?.data) ? response.data : null;
  const detail = isRecord(data?.detail) ? data.detail : null;
  if (["insufficient_storage", "file_permission_denied", "processing_out_of_memory"].includes(String(detail?.code))) return false;
  if (detail?.recoverable === false) return false;
  const status = response?.status;
  return typeof status !== "number" || status < 400 || status >= 500 || [408, 409, 425, 429].includes(status);
}

/** Debounced, single-flight recovery. Pausing never changes editor or dirty state. */
export function createRecoveryScheduler(options: {
  needed: () => boolean;
  ready: () => boolean;
  save: () => Promise<void>;
  onError: (error: unknown) => void;
  delay?: number;
  retryDelay?: number;
}) {
  const delay = options.delay ?? 5000;
  const retryDelay = options.retryDelay ?? 2000;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let pending = false;
  let stopped = false;
  let failures = 0;
  let running: Promise<void> | null = null;
  let requestedAt = 0;
  let requestVersion = 0;
  let paused = false;

  const schedule = (ms: number) => {
    clearTimeout(timer);
    timer = setTimeout(() => { timer = undefined; void flush(); }, ms);
  };
  const flush = async () => {
    if (stopped || paused || running || !pending) return;
    if (!options.needed()) { pending = false; return; }
    if (!options.ready()) { schedule(retryDelay); return; }
    pending = false;
    const attemptVersion = requestVersion;
    running = (async () => {
      try { await options.save(); failures = 0; }
      catch (error) {
        pending = true;
        failures += 1;
        paused = attemptVersion === requestVersion && !isRecoveryRetryable(error);
        options.onError(error);
      }
    })();
    await running;
    running = null;
    if (!stopped && !paused && pending) schedule(failures ? Math.min(30_000, retryDelay * 2 ** Math.min(failures - 1, 4)) : delay);
  };
  return {
    request() {
      stopped = false;
      paused = false;
      requestVersion += 1;
      if (!pending) requestedAt = Date.now();
      pending = true;
      failures = 0;
      if (!running) schedule(Math.max(0, Math.min(delay, 30_000 - (Date.now() - requestedAt))));
    },
    wake() { if (!stopped && !paused && pending && !running) schedule(0); },
    settled() { return running ?? Promise.resolve(); },
    stop() { stopped = true; pending = false; clearTimeout(timer); },
  };
}
