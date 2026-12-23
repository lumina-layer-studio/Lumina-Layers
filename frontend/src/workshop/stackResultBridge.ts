/**
 * Host-side bridge for Workshop API 1.3.0 `stackResult.read` and
 * `file.download`.
 *
 * Security invariants:
 * - Only committed converter sessions are readable; pending or unknown
 *   commits fail with `stack-result-uncommitted` so a half-applied edit never
 *   reaches a module.
 * - Snapshot identities are host-minted opaque tokens. Raw `session_id`s,
 *   `/api/files/...` URLs, and disk paths never cross the sandbox boundary.
 * - Live UI hints (coating toggle, coating height, active nozzle size) are
 *   assembled here, after the snapshot passed its revision and lifecycle
 *   checks. They never participate in `contentRevision` and never make a
 *   snapshot stale on their own.
 * - `file.download` triggers `<a download>` only in the trusted top-level
 *   host document, never inside the sandboxed module frame. Each bridge keeps
 *   at most two independent URL leases, and every URL is revoked after 60 s,
 *   on trigger failure, or on `dispose()`.
 * - Bytes and URLs live only in this module's in-memory leases. They are never
 *   included in diagnostics, bug reports, or error messages.
 * 宿主侧 1.3.0 桥：已提交会话守卫、不透明快照令牌、实时提示唯一组装点与受信顶层下载租约。
 */

import {
  toStackResultHttpError,
  type StackResultHttpApi,
  type StackResultReadOptions,
  type StackResultReadResult,
  type StackResultSnapshot,
} from "../api/stackResult";
import {
  RpcPayloadValidationError,
  assertStackResultBinaryBudget,
  assertStackResultSourceImage,
} from "./runtime/payloadValidation";
import {
  WorkshopRpcHandlerError,
  type WorkshopRpcHandler,
  type WorkshopRpcHandlers,
} from "./runtime/rpcHost";

export type StackResultCommitStatus =
  | "idle"
  | "pending"
  | "committed"
  | "failed"
  | "unknown";

export interface StackResultSessionState {
  sessionId: string | null;
  contentCommitStatus: StackResultCommitStatus;
  /** Newest server-confirmed content revision, when known. */
  contentRevision?: number | null;
}

/**
 * Raw live state sampled once per read. The bridge turns it into the optional
 * snapshot hints; it never reaches the backend or `contentRevision`.
 * 每次读取采样一次的原始实时状态，由桥转换为可选快照提示。
 */
export interface StackResultLiveHints {
  /** null when the coating toggle or surface-mode state is unavailable. */
  coating: {
    enableCoating: boolean;
    modelSurfaceEnabled: boolean;
    heightMm: unknown;
  } | null;
  /** null when the converter settings source is unavailable. */
  nozzleSize: { raw: unknown } | null;
}

export type StackResultTokenPrefix = "snap";

/**
 * Top-level trusted host realm used to create and click the download anchor.
 * The sandboxed module frame never provides this host.
 * 受信宿主顶层 realm；沙箱模块帧永远不会提供此宿主。
 */
export interface TrustedDownloadHost {
  document: Pick<Document, "createElement"> & {
    body: Pick<HTMLElement, "appendChild">;
  };
  /** Must expose the same document object as `document` above. */
  window: Pick<Window, "document">;
}

export interface CreateStackResultBridgeOptions {
  api: StackResultHttpApi;
  /** Read the live converter session from the host store. */
  getSession(): StackResultSessionState;
  /**
   * Sample the live converter and settings state once per read. Return null
   * (or a null field) when the corresponding source is unavailable so the
   * hint is omitted instead of guessed.
   */
  getLiveHints?(): StackResultLiveHints | null;
  /** Deterministic token factory for tests. */
  createToken?: (prefix: StackResultTokenPrefix) => string;
  /** Override the trusted top-level download trigger in tests. */
  triggerDownload?: (
    url: string,
    fileName: string,
    signal: AbortSignal,
  ) => Promise<void>;
  /** Override `URL.createObjectURL` for deterministic lease tests. */
  createObjectUrl?: (blob: Blob) => string;
  /** Override `URL.revokeObjectURL` for deterministic lease tests. */
  revokeObjectUrl?: (url: string) => void;
  /** Override the trusted top-level host realm in tests. */
  downloadHost?: TrustedDownloadHost;
}

export interface StackResultBridge {
  readonly handlers: WorkshopRpcHandlers;
  /**
   * Reopen a disposed bridge. React StrictMode mounts, unmounts, and remounts
   * the panel with the same bridge instance; without this the second mount
   * would stay closed forever.
   * 重新启用已被 dispose 的桥。
   */
  activate(): void;
  dispose(): void;
}

interface DownloadLease {
  url: string | null;
  timer: ReturnType<typeof setTimeout> | null;
}

/** Every download URL stays alive long enough for the browser save. */
const DOWNLOAD_URL_TTL_MS = 60 * 1000;
/** One bridge may hold two independent URL leases at a time. */
const MAX_ACTIVE_DOWNLOAD_LEASES = 2;
const COATING_HEIGHT_MIN_MM = 0.04;
const COATING_HEIGHT_MAX_MM = 0.12;
const MAX_ACTIVE_NOZZLE_MM = 2.0;
const HEX_COLOR = /^#[0-9a-fA-F]{6}$/;

function fail(code: string, message: string, retryable = false): never {
  throw new WorkshopRpcHandlerError(code, message, retryable);
}

/**
 * A session is readable when no edit is in flight. `idle` (no edits yet) and
 * `committed` are safe; `pending`, `unknown`, and `failed` may still reflect
 * uncommitted optimistic state.
 * 只有空闲或已提交的会话可读；挂起、未知或失败的编辑一律拦截。
 */
export function isCommittedSessionStatus(
  status: StackResultCommitStatus,
): boolean {
  return status === "idle" || status === "committed";
}

function defaultToken(prefix: StackResultTokenPrefix): string {
  const bytes = new Uint8Array(16);
  const cryptoApi = globalThis.crypto;
  if (cryptoApi !== undefined && typeof cryptoApi.getRandomValues === "function") {
    cryptoApi.getRandomValues(bytes);
  } else {
    for (let index = 0; index < bytes.length; index += 1) {
      bytes[index] = Math.floor(Math.random() * 256);
    }
  }
  const suffix = Array.from(bytes, (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
  return `${prefix}_${suffix}`;
}

/**
 * Create and click a `<a download>` in the trusted top-level host document.
 * The sandboxed module frame cannot run this code, and Electron only permits
 * the trusted host frame to start a download, so this path satisfies
 * `isAllowedWorkshopDownload`.
 * 在宿主顶层受信文档创建并点击下载锚点；沙箱 iframe 无法执行此代码。
 */
export function triggerTrustedBlobDownload(
  url: string,
  fileName: string,
  host: TrustedDownloadHost,
): void {
  if (host.window.document !== host.document) {
    throw new Error(
      "A trusted top-level host window is required to download.",
    );
  }
  const link = host.document.createElement("a");
  link.href = url;
  link.download = fileName;
  link.rel = "noopener";
  link.style.display = "none";
  host.document.body.appendChild(link);
  try {
    link.click();
  } finally {
    link.remove();
  }
}

function defaultDownloadHost(): TrustedDownloadHost {
  const windowRef = globalThis.window;
  const documentRef = globalThis.document;
  if (windowRef === undefined || documentRef === undefined) {
    throw new Error("A trusted host document is required to download.");
  }
  return { document: documentRef, window: windowRef };
}

function normalizeHexColor(value: string): string {
  return HEX_COLOR.test(value) ? value.toUpperCase() : value;
}

function coatingHeightMm(value: unknown): number | null {
  return typeof value === "number" &&
    Number.isFinite(value) &&
    value >= COATING_HEIGHT_MIN_MM &&
    value <= COATING_HEIGHT_MAX_MM
    ? value
    : null;
}

function activeNozzleSizeMm(raw: unknown): number | null {
  if (typeof raw !== "string") {
    return null;
  }
  const parsed = Number(raw);
  return Number.isFinite(parsed) &&
    parsed > 0 &&
    parsed <= MAX_ACTIVE_NOZZLE_MM
    ? parsed
    : null;
}

/**
 * Drop any source image from a snapshot the module did not opt into, so an
 * unsolicited transport field is never exposed or counted toward the budget.
 * 未显式请求时剥离源图，避免未请求数据透传或计入预算。
 */
function withoutSourceImage(snapshot: StackResultSnapshot): StackResultSnapshot {
  if (snapshot.sourceImage === undefined) {
    return snapshot;
  }
  const copy: StackResultSnapshot = { ...snapshot };
  delete copy.sourceImage;
  return copy;
}

/**
 * Return a copy of the committed snapshot with the host-minted token, the
 * normalized hex colors, the optional validated source image and the optional
 * live UI hints. The source image is rebuilt from the four whitelisted fields
 * only, so no wire alias or private field can reach the MessagePort.
 * 返回快照副本：替换宿主令牌、归一化十六进制颜色、白名单重建可选源图并注入实时提示。
 */
function buildSnapshot(
  source: StackResultSnapshot,
  snapshotId: string,
  hints: StackResultLiveHints | null,
  sourceImage: StackResultSnapshot["sourceImage"],
): StackResultSnapshot {
  const snapshot: StackResultSnapshot = {
    ...source,
    snapshotId,
    filaments: source.filaments.map((filament) => ({
      ...filament,
      hex: normalizeHexColor(filament.hex),
    })),
    entries: source.entries.map((entry) => ({
      ...entry,
      matchedHex: normalizeHexColor(entry.matchedHex),
    })),
  };
  delete snapshot.sourceImage;
  if (sourceImage !== undefined) {
    snapshot.sourceImage = {
      mimeType: sourceImage.mimeType,
      widthPx: sourceImage.widthPx,
      heightPx: sourceImage.heightPx,
      pngBuffer: sourceImage.pngBuffer,
    };
  }
  if (hints === null) {
    return snapshot;
  }
  if (hints.coating !== null) {
    // The coating film only applies outside model-surface mode; the boolean is
    // never null.
    // 仅在非表面模式下启用涂层；布尔值绝不为 null。
    const enabled =
      hints.coating.enableCoating && !hints.coating.modelSurfaceEnabled;
    snapshot.enableCoating = enabled;
    snapshot.coatingHeightMm = enabled
      ? coatingHeightMm(hints.coating.heightMm)
      : null;
  }
  if (hints.nozzleSize !== null) {
    snapshot.activeNozzleSizeMm = activeNozzleSizeMm(hints.nozzleSize.raw);
  }
  return snapshot;
}

export function createStackResultBridge(
  options: CreateStackResultBridgeOptions,
): StackResultBridge {
  const createToken = options.createToken ?? defaultToken;
  const createObjectUrl =
    options.createObjectUrl ?? ((blob: Blob) => URL.createObjectURL(blob));
  const revokeObjectUrl =
    options.revokeObjectUrl ?? ((url: string) => URL.revokeObjectURL(url));
  const triggerDownload =
    options.triggerDownload ??
    ((url: string, fileName: string, signal: AbortSignal) => {
      if (signal.aborted) {
        return Promise.reject(new Error("The download was cancelled."));
      }
      triggerTrustedBlobDownload(
        url,
        fileName,
        options.downloadHost ?? defaultDownloadHost(),
      );
      return Promise.resolve();
    });
  const leases = new Set<DownloadLease>();
  let disposed = false;
  /**
   * Monotonic lifecycle generation. `dispose()` bumps it and aborts the active
   * controller, so a request that completes after a `dispose()`/`activate()`
   * cycle can never publish state into the next generation.
   * 单调递增的生命周期代次：dispose 后完成的旧请求不得写入新代次状态。
   */
  let lifecycleGeneration = 0;
  let lifecycleController = new AbortController();

  /**
   * Combine the RPC signal with the current lifecycle signal. The returned
   * controller aborts when either parent aborts; `release()` removes both
   * listeners so repeated handler calls do not leak subscriptions.
   * 合并 RPC 与生命周期信号，并在请求结束时释放联动监听。
   */
  const beginLifecycleRequest = (
    rpcSignal: AbortSignal,
  ): { generation: number; signal: AbortSignal; release: () => void } => {
    const generation = lifecycleGeneration;
    const controller = new AbortController();
    const forward = (): void => {
      if (!controller.signal.aborted) {
        controller.abort();
      }
    };
    const parents = [lifecycleController.signal, rpcSignal];
    for (const parent of parents) {
      if (parent.aborted) {
        forward();
        break;
      }
      parent.addEventListener("abort", forward, { once: true });
    }
    return {
      generation,
      signal: controller.signal,
      release: () => {
        for (const parent of parents) {
          parent.removeEventListener("abort", forward);
        }
      },
    };
  };

  const isLifecycleStale = (generation: number): boolean =>
    disposed || generation !== lifecycleGeneration;

  /**
   * Release one download lease exactly once. Called by the 60 s timer, by a
   * failed trigger, and by `dispose()` so bytes never linger in host memory.
   * The URL is never logged or included in diagnostics.
   */
  const releaseLease = (lease: DownloadLease): void => {
    if (!leases.delete(lease)) {
      return;
    }
    if (lease.timer !== null) {
      clearTimeout(lease.timer);
      lease.timer = null;
    }
    if (lease.url !== null) {
      const url = lease.url;
      lease.url = null;
      revokeObjectUrl(url);
    }
  };

  /**
   * Read the live hints once. The snapshot was already committed and passed
   * the lifecycle check; hint state may lag the snapshot and never affects
   * `contentRevision`.
   * 已提交快照通过校验后再采样一次实时提示；提示不参与版本哈希。
   */
  const readLiveHints = (): StackResultLiveHints | null => {
    if (options.getLiveHints === undefined) {
      return null;
    }
    return options.getLiveHints();
  };

  const stackResultRead: WorkshopRpcHandler = async (payload, context) => {
    if (disposed) {
      return fail("stack-result-unavailable", "The host bridge is closed.");
    }
    const lifecycle = beginLifecycleRequest(context.signal);
    try {
      const request = payload as StackResultReadOptions;
      const session = options.getSession();
      if (session.sessionId === null) {
        return { available: false, reason: "no-active-session" };
      }
      if (!isCommittedSessionStatus(session.contentCommitStatus)) {
        return fail(
          "stack-result-uncommitted",
          "Finish the current converter edit before reading stack results.",
          true,
        );
      }
      const result = await options.api
        .readStackSnapshot(session.sessionId, request, lifecycle.signal)
        .catch((error: unknown): StackResultReadResult => {
          if (error instanceof WorkshopRpcHandlerError) throw error;
          throw toStackResultHttpError(
            error,
            "stack-result-unavailable",
            "The committed stack snapshot could not be read.",
          );
        });
      if (isLifecycleStale(lifecycle.generation)) {
        return fail(
          "stack-result-unavailable",
          "The host bridge was closed while the stack snapshot was read.",
        );
      }
      if (!result.available) {
        return result;
      }
      // The snapshot must still match the committed session it was read from;
      // a commit that landed during the read makes it stale.
      // 读取期间提交的新版本使快照过期。
      const current = options.getSession();
      if (
        (current.sessionId !== null && current.sessionId !== session.sessionId) ||
        (typeof current.contentRevision === "number" &&
          Number.isFinite(current.contentRevision) &&
          current.contentRevision !== result.snapshot.contentRevision)
      ) {
        return fail(
          "stack-snapshot-stale",
          "The converter content changed after this snapshot was read.",
          true,
        );
      }
      // Only a strict boolean true opts into the optional source image. When
      // absent or false, any unsolicited sourceImage is stripped before budget
      // accounting and never reaches the module.
      const wantsSourceImage = request.includeSourceImage === true;
      const candidate = wantsSourceImage
        ? result.snapshot
        : withoutSourceImage(result.snapshot);
      try {
        if (wantsSourceImage) {
          assertStackResultSourceImage(candidate);
        }
        assertStackResultBinaryBudget(candidate);
      } catch (error) {
        if (error instanceof RpcPayloadValidationError) {
          if (error.code === "rpc-binary-too-large") {
            return fail(
              "rpc-binary-too-large",
              "The stack result exceeded the supported binary budget.",
            );
          }
          return fail(
            "rpc-payload-invalid",
            "The stack result payload is invalid.",
          );
        }
        throw error;
      }
      const snapshot = buildSnapshot(
        candidate,
        createToken("snap"),
        readLiveHints(),
        wantsSourceImage ? candidate.sourceImage : undefined,
      );
      return { available: true, snapshot };
    } finally {
      lifecycle.release();
    }
  };

  const fileDownload: WorkshopRpcHandler = async (payload, context) => {
    if (disposed) {
      return fail("file-download-failed", "The host bridge is closed.");
    }
    const lifecycle = beginLifecycleRequest(context.signal);
    const request = payload as {
      fileName: string;
      mimeType: string;
      content: ArrayBuffer;
    };
    try {
      if (leases.size >= MAX_ACTIVE_DOWNLOAD_LEASES) {
        return fail(
          "rpc-rate-limited",
          "Too many file downloads are active; retry shortly.",
          true,
        );
      }
      // Reserve the slot before copying so concurrent calls cannot exceed the
      // two-lease budget.
      // 拷贝前先占位，避免并发调用突破两个租约的上限。
      const lease: DownloadLease = { url: null, timer: null };
      leases.add(lease);
      let url: string;
      try {
        const hostBytes = new Uint8Array(request.content.byteLength);
        hostBytes.set(new Uint8Array(request.content));
        url = createObjectUrl(
          new Blob([hostBytes.buffer], { type: request.mimeType }),
        );
      } catch {
        releaseLease(lease);
        return fail(
          "file-download-failed",
          "The file could not be saved to this device.",
        );
      }
      lease.url = url;
      lease.timer = setTimeout(
        () => releaseLease(lease),
        DOWNLOAD_URL_TTL_MS,
      );
      try {
        await triggerDownload(url, request.fileName, lifecycle.signal);
      } catch {
        releaseLease(lease);
        return fail(
          "file-download-failed",
          "The file could not be saved to this device.",
        );
      }
      if (isLifecycleStale(lifecycle.generation)) {
        releaseLease(lease);
        return fail(
          "file-download-failed",
          "The host bridge was closed during the download.",
        );
      }
      return {
        status: "triggered",
        fileName: request.fileName,
        mimeType: request.mimeType,
        sizeBytes: request.content.byteLength,
      };
    } finally {
      lifecycle.release();
    }
  };

  return {
    handlers: {
      "stackResult.read": stackResultRead,
      "file.download": fileDownload,
    },
    activate(): void {
      disposed = false;
      lifecycleController = new AbortController();
    },
    dispose(): void {
      disposed = true;
      lifecycleGeneration += 1;
      lifecycleController.abort();
      for (const lease of [...leases]) {
        releaseLease(lease);
      }
    },
  };
}
