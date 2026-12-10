/**
 * Host-side bridge for Workshop API 1.3.0 `stackResult.read`,
 * `swatchCard.generate`, and `swatchCard.download`.
 *
 * Security invariants:
 * - Only committed converter sessions are readable; pending or unknown
 *   commits fail with `stack-result-uncommitted` so a half-applied edit never
 *   reaches a module.
 * - Snapshot and download identities are host-minted opaque tokens bound to
 *   `(moduleId, backend handle)`. Raw `session_id`s, `/api/files/...` URLs,
 *   and disk paths never cross the sandbox boundary.
 * - Each module may run one swatch-card generation at a time; a second call
 *   fails with `swatch-card-busy`.
 * - Downloading happens in the top-level trusted document via resource
 *   availability + `<a download>`, so Electron `isAllowedWorkshopDownload`
 *   sees a trusted frame.
 * - Tokens live only in this module's in-memory maps. They are never included
 *   in diagnostics, bug reports, or error messages.
 * 宿主侧 1.3.0 桥：已提交会话守卫、模块作用域不透明令牌、单模块并发限流与受信下载。
 */

import { assertResourceDownloadAvailable } from "../api/client";
import {
  swatchCardFileUrl,
  toSwatchCardHttpError,
  type StackResultReadOptions,
  type StackResultReadResult,
  type StackResultSnapshot,
  type SwatchCardArtifact,
  type SwatchCardDownloadMimeType,
  type SwatchCardDownloadRequest,
  type SwatchCardGenerateCardRequest,
  type SwatchCardHttpApi,
  type SwatchCardMimeType,
} from "../api/swatchCard";
import {
  assertStackResultBinaryBudget,
} from "./runtime/payloadValidation";
import {
  WorkshopRpcHandlerError,
  type WorkshopRpcHandler,
  type WorkshopRpcHandlers,
} from "./runtime/rpcHost";

export type StackSwatchCommitStatus =
  | "idle"
  | "pending"
  | "committed"
  | "failed"
  | "unknown";

export interface StackSwatchSessionState {
  sessionId: string | null;
  contentCommitStatus: StackSwatchCommitStatus;
  /** Newest server-confirmed content revision, when known. */
  contentRevision?: number | null;
}

export type StackSwatchTokenPrefix = "snap" | "dl";

/**
 * Active host converter target copied into a `mode: "card"` request when the
 * module keeps `useActiveConverterTarget` enabled.
 * 模块请求沿用活跃转换目标时透传的宿主设备参数。
 */
export interface ActiveConverterTarget {
  printerId?: string | null;
  slicer?: string | null;
  nozzleSize?: string | null;
  deviceProfileId?: string | null;
  buildPlateId?: string | null;
  custom3mfTemplateId?: string | null;
  enableWipeTowerAutoPlacement?: boolean;
}

/** Trim a selection id and collapse blank values to `null`. */
function normalizeId(value: string | null | undefined): string | null | undefined {
  if (value === undefined) return undefined;
  const trimmed = typeof value === "string" ? value.trim() : "";
  return trimmed.length > 0 ? trimmed : null;
}

/**
 * Normalize the host converter target before it reaches the swatch-card API.
 *
 * Empty or whitespace-only ids become `null`, and a build plate is dropped
 * whenever no device profile identifies the machine it belongs to. The backend
 * rejects `build_plate_id` without `device_profile_id` with HTTP 422, and the
 * settings store deliberately keeps the previous plate after a slicer/printer/
 * nozzle change while clearing the profile, so a dangling plate would
 * otherwise break every 3MF export until the settings panel remounts.
 * 归一化活动转换目标：空串归一为 null，无设备配置时丢弃悬空板型。
 */
export function normalizeActiveConverterTarget(
  target: ActiveConverterTarget | null,
): ActiveConverterTarget | null {
  if (!target) return null;
  const deviceProfileId = normalizeId(target.deviceProfileId);
  return {
    printerId: normalizeId(target.printerId),
    slicer: normalizeId(target.slicer),
    nozzleSize: normalizeId(target.nozzleSize),
    deviceProfileId,
    buildPlateId: deviceProfileId ? normalizeId(target.buildPlateId) : null,
    custom3mfTemplateId: normalizeId(target.custom3mfTemplateId),
    enableWipeTowerAutoPlacement: target.enableWipeTowerAutoPlacement,
  };
}

export interface CreateStackSwatchBridgeOptions {
  api: SwatchCardHttpApi;
  /** Read the live converter session from the host store. */
  getSession(): StackSwatchSessionState;
  /**
   * Read the active converter device from the host main workspace. Only read
   * when a card request keeps `useActiveConverterTarget` enabled.
   */
  getActiveConverterTarget?(): ActiveConverterTarget | null;
  now?: () => number;
  /** Deterministic token factory for tests. */
  createToken?: (prefix: StackSwatchTokenPrefix) => string;
  /** Override the trusted top-level download trigger in tests. */
  download?: (url: string, fileName: string, signal?: AbortSignal) => Promise<void>;
  /** Override `URL.createObjectURL` for deterministic client-buffer tests. */
  createObjectUrl?: (blob: Blob) => string;
  /** Override `URL.revokeObjectURL` for deterministic client-buffer tests. */
  revokeObjectUrl?: (url: string) => void;
}

export interface StackSwatchBridge {
  readonly handlers: WorkshopRpcHandlers;
  /**
   * Reopen a disposed bridge without reviving tokens cleared by `dispose()`.
   * React StrictMode mounts, unmounts, and remounts the panel with the same
   * bridge instance; without this the second mount would stay closed forever.
   * 重新启用已被 dispose 的桥；不复活 dispose 清空的令牌。
   */
  activate(): void;
  dispose(): void;
}

interface SnapshotRecord {
  moduleId: string;
  sessionId: string;
  contentRevision: number;
  backendSnapshotId: string;
  expiresAtMs: number;
  entryIds: ReadonlySet<string>;
  entryCount: number;
}

interface DownloadRecord {
  moduleId: string;
  fileId: string;
  /** Backend-minted download handle used to pack a bundle. */
  backendDownloadToken: string;
  url: string;
  fileName: string;
  mimeType: SwatchCardMimeType;
  sizeBytes: number;
  entryCount: number;
  expiresAtMs: number;
}

interface SwatchCardArtifactDescriptor {
  downloadToken: string;
  fileName: string;
  mimeType: SwatchCardMimeType;
  sizeBytes: number;
  cardIndex: number | null;
  entryCount: number;
  plateWidthMm: number | null;
  plateHeightMm: number | null;
  totalThicknessMm: number | null;
  expiresAt: string;
  warnings: string[];
}

interface SwatchCardGenerateResponse {
  kind: "card" | "bundle";
  artifact: SwatchCardArtifactDescriptor;
}

interface SwatchCardDownloadResponse {
  status: "triggered";
  fileName: string;
  mimeType: SwatchCardDownloadMimeType;
  sizeBytes: number;
}

type SwatchGeneratePayload =
  | ({
      mode: "card";
      snapshotId: string;
    } & SwatchCardGenerateCardRequest)
  | {
      mode: "bundle";
      snapshotId: string;
      bundleTitle: string;
      cardDownloadTokens: string[];
    };

const STACK_SNAPSHOT_TTL_MS = 15 * 60 * 1000;
const SWATCH_DOWNLOAD_TTL_MS = 60 * 60 * 1000;
/** Client-buffer `blob:` URLs stay valid long enough for the browser save. */
const CLIENT_DOWNLOAD_URL_TTL_MS = 60 * 1000;

interface ClientDownloadLease {
  url: string;
  timer: ReturnType<typeof setTimeout>;
}

/**
 * A session is readable when no edit is in flight. `idle` (no edits yet) and
 * `committed` are safe; `pending`, `unknown`, and `failed` may still reflect
 * uncommitted optimistic state.
 * 只有空闲或已提交的会话可读；挂起、未知或失败的编辑一律拦截。
 */
export function isCommittedSessionStatus(
  status: StackSwatchCommitStatus,
): boolean {
  return status === "idle" || status === "committed";
}

function fail(code: string, message: string, retryable = false): never {
  throw new WorkshopRpcHandlerError(code, message, retryable);
}

function defaultToken(prefix: StackSwatchTokenPrefix): string {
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
 * Trigger a download from the top-level trusted host document. The sandboxed
 * module frame cannot run this code; Electron only permits the trusted host
 * frame to start a download, so this path satisfies `isAllowedWorkshopDownload`.
 * 在宿主顶层受信文档触发下载；沙箱 iframe 无法执行此代码。
 */
async function trustedDownload(
  url: string,
  fileName: string,
  signal?: AbortSignal,
): Promise<void> {
  await assertResourceDownloadAvailable(
    url,
    signal === undefined ? undefined : { signal },
  );
  if (signal?.aborted) {
    throw new Error("The download was cancelled.");
  }
  const documentRef = globalThis.document;
  if (documentRef === undefined) {
    throw new Error("A trusted host document is required to download.");
  }
  const link = documentRef.createElement("a");
  link.href = url;
  link.download = fileName;
  link.rel = "noopener";
  link.style.display = "none";
  documentRef.body.appendChild(link);
  try {
    link.click();
  } finally {
    link.remove();
  }
}

function expiryMillis(
  value: string,
  now: number,
  fallbackMs: number,
): number {
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : now + fallbackMs;
}

export function createStackSwatchBridge(
  options: CreateStackSwatchBridgeOptions,
): StackSwatchBridge {
  const now = options.now ?? Date.now;
  const createToken = options.createToken ?? defaultToken;
  const download = options.download ?? trustedDownload;
  const createObjectUrl =
    options.createObjectUrl ?? ((blob: Blob) => URL.createObjectURL(blob));
  const revokeObjectUrl =
    options.revokeObjectUrl ?? ((url: string) => URL.revokeObjectURL(url));
  const snapshots = new Map<string, SnapshotRecord>();
  const downloads = new Map<string, DownloadRecord>();
  const clientDownloadLeases = new Set<ClientDownloadLease>();
  const generatingModules = new Set<string>();
  let disposed = false;
  /**
   * Monotonic lifecycle generation. `dispose()` bumps it and aborts the active
   * controller, so a request that completes after a `dispose()`/`activate()`
   * cycle can never publish tokens into the next generation's maps.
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
   * Release one client-buffer `blob:` URL exactly once. Called by the 60 s
   * timer and by `dispose()` so bytes never linger in host memory. The URL is
   * never logged or included in diagnostics.
   */
  const releaseClientDownload = (lease: ClientDownloadLease): void => {
    if (!clientDownloadLeases.delete(lease)) {
      return;
    }
    clearTimeout(lease.timer);
    revokeObjectUrl(lease.url);
  };

  const resolveSnapshot = (
    token: string,
    moduleId: string,
  ): SnapshotRecord => {
    // Same gate as `stackResult.read`: a pending/failed/unknown edit may still
    // reflect optimistic state, so neither card nor bundle export may proceed.
    // 与读取同口径：未提交/pending 编辑态下 card 与 bundle 一律拒绝。
    const session = options.getSession();
    if (!isCommittedSessionStatus(session.contentCommitStatus)) {
      return fail(
        "stack-result-uncommitted",
        "Finish the current converter edit before exporting swatch cards.",
        true,
      );
    }
    const record = snapshots.get(token);
    if (record === undefined || record.moduleId !== moduleId) {
      return fail(
        "stack-result-unavailable",
        "The committed stack snapshot is no longer available.",
        true,
      );
    }
    if (record.expiresAtMs <= now()) {
      snapshots.delete(token);
      return fail(
        "stack-snapshot-expired",
        "The committed stack snapshot has expired.",
        true,
      );
    }
    if (
      session.sessionId !== null &&
      session.sessionId !== record.sessionId
    ) {
      return fail(
        "stack-snapshot-stale",
        "The active converter session changed after this snapshot was read.",
        true,
      );
    }
    if (
      typeof session.contentRevision === "number" &&
      Number.isFinite(session.contentRevision) &&
      session.contentRevision !== record.contentRevision
    ) {
      return fail(
        "stack-snapshot-stale",
        "The converter content changed after this snapshot was read.",
        true,
      );
    }
    return record;
  };

  const resolveDownload = (
    token: string,
    moduleId: string,
  ): DownloadRecord => {
    const record = downloads.get(token);
    // Unknown and cross-module tokens are indistinguishable to the module so
    // one module can never probe another module's download state.
    if (record === undefined || record.moduleId !== moduleId) {
      return fail(
        "swatch-card-download-expired",
        "The swatch-card download is no longer available.",
        true,
      );
    }
    if (record.expiresAtMs <= now()) {
      downloads.delete(token);
      return fail(
        "swatch-card-download-expired",
        "The swatch-card download has expired.",
        true,
      );
    }
    return record;
  };

  const publicArtifact = (
    artifact: SwatchCardArtifact,
    downloadToken: string,
  ): SwatchCardArtifactDescriptor => ({
    downloadToken,
    fileName: artifact.fileName,
    mimeType: artifact.mimeType,
    sizeBytes: artifact.sizeBytes,
    cardIndex: artifact.cardIndex,
    entryCount: artifact.entryCount,
    plateWidthMm: artifact.plateWidthMm,
    plateHeightMm: artifact.plateHeightMm,
    totalThicknessMm: artifact.totalThicknessMm,
    expiresAt: artifact.expiresAt,
    warnings: [...artifact.warnings],
  });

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
          throw toSwatchCardHttpError(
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
      assertStackResultBinaryBudget(result.snapshot);
      const snapshotId = createToken("snap");
      snapshots.set(snapshotId, {
        moduleId: context.identity.moduleId,
        sessionId: session.sessionId,
        contentRevision: result.snapshot.contentRevision,
        backendSnapshotId: result.snapshot.snapshotId,
        expiresAtMs: expiryMillis(
          result.snapshot.expiresAt,
          now(),
          STACK_SNAPSHOT_TTL_MS,
        ),
        entryIds: new Set(
          result.snapshot.entries.map((entry) => entry.entryId),
        ),
        entryCount: result.snapshot.entries.length,
      });
      const snapshot: StackResultSnapshot = {
        ...result.snapshot,
        snapshotId,
      };
      return { available: true, snapshot };
    } finally {
      lifecycle.release();
    }
  };

  const swatchCardGenerate: WorkshopRpcHandler = async (
    payload,
    context,
  ) => {
    if (disposed) {
      return fail("swatch-card-export-failed", "The host bridge is closed.");
    }
    const lifecycle = beginLifecycleRequest(context.signal);
    const { moduleId } = context.identity;
    let holdsGenerationLock = false;
    try {
      const request = payload as SwatchGeneratePayload;
      const snapshot = resolveSnapshot(request.snapshotId, moduleId);
      if (request.mode === "card") {
        for (const entryId of request.entryIds) {
          if (!snapshot.entryIds.has(entryId)) {
            return fail(
              "swatch-card-entry-unknown",
              "The swatch card references an unknown stack entry.",
            );
          }
        }
      }
      if (generatingModules.has(moduleId)) {
        return fail(
          "swatch-card-busy",
          "Another swatch card is still being generated for this module.",
          true,
        );
      }
      generatingModules.add(moduleId);
      holdsGenerationLock = true;
      let artifact: SwatchCardArtifact;
      try {
        if (request.mode === "card") {
          const useActiveTarget = request.useActiveConverterTarget !== false;
          const target = useActiveTarget
            ? normalizeActiveConverterTarget(
                options.getActiveConverterTarget?.() ?? null,
              )
            : null;
          artifact = await options.api.generateCard(
            snapshot.sessionId,
            snapshot.backendSnapshotId,
            {
              cardIndex: request.cardIndex,
              totalCards: request.totalCards,
              cardTitle: request.cardTitle,
              entryIds: [...request.entryIds],
              layout: request.layout,
              useActiveConverterTarget: useActiveTarget,
              ...(target?.printerId !== undefined
                ? { printerId: target.printerId }
                : {}),
              ...(target?.slicer !== undefined
                ? { slicer: target.slicer }
                : {}),
              ...(target?.nozzleSize !== undefined
                ? { nozzleSize: target.nozzleSize }
                : {}),
              ...(target?.deviceProfileId !== undefined
                ? { deviceProfileId: target.deviceProfileId }
                : {}),
              ...(target?.buildPlateId !== undefined
                ? { buildPlateId: target.buildPlateId }
                : {}),
              ...(target?.custom3mfTemplateId !== undefined
                ? { custom3mfTemplateId: target.custom3mfTemplateId }
                : {}),
              ...(target?.enableWipeTowerAutoPlacement !== undefined
                ? {
                    enableWipeTowerAutoPlacement:
                      target.enableWipeTowerAutoPlacement,
                  }
                : {}),
            },
            lifecycle.signal,
          );
        } else {
          const files = request.cardDownloadTokens.map((token) =>
            resolveDownload(token, moduleId),
          );
          artifact = await options.api.generateBundle(
            snapshot.sessionId,
            snapshot.backendSnapshotId,
            {
              bundleTitle: request.bundleTitle,
              cardDownloadTokens: files.map(
                (file) => file.backendDownloadToken,
              ),
            },
            lifecycle.signal,
          );
        }
      } catch (error) {
        if (error instanceof WorkshopRpcHandlerError) throw error;
        throw toSwatchCardHttpError(
          error,
          "swatch-card-export-failed",
          "The swatch card could not be generated.",
        );
      }
      // A request that completes after dispose()/activate() must never mint a
      // download token into the new generation's map.
      // 代次过期的完成结果不得写入 downloads。
      if (isLifecycleStale(lifecycle.generation)) {
        return fail(
          "swatch-card-export-failed",
          "The host bridge was closed while the swatch card was generated.",
        );
      }
      const downloadToken = createToken("dl");
      downloads.set(downloadToken, {
        moduleId,
        fileId: artifact.fileId,
        backendDownloadToken: artifact.backendDownloadToken,
        url: swatchCardFileUrl(artifact.fileId),
        fileName: artifact.fileName,
        mimeType: artifact.mimeType,
        sizeBytes: artifact.sizeBytes,
        entryCount: artifact.entryCount,
        expiresAtMs: expiryMillis(
          artifact.expiresAt,
          now(),
          SWATCH_DOWNLOAD_TTL_MS,
        ),
      });
      const response: SwatchCardGenerateResponse = {
        kind: request.mode,
        artifact: publicArtifact(artifact, downloadToken),
      };
      return response;
    } finally {
      lifecycle.release();
      // Only the generation that acquired the lock may release it; a stale
      // completion must not clear a newer generation's lock for the same module.
      // 仅同代次释放生成锁，避免误删新代次的锁。
      if (holdsGenerationLock && lifecycle.generation === lifecycleGeneration) {
        generatingModules.delete(moduleId);
      }
    }
  };

  const swatchCardDownload: WorkshopRpcHandler = async (
    payload,
    context,
  ) => {
    if (disposed) {
      return fail(
        "swatch-card-download-expired",
        "The host bridge is closed.",
      );
    }
    const lifecycle = beginLifecycleRequest(context.signal);
    try {
      const request = payload as SwatchCardDownloadRequest;
      if ("downloadToken" in request) {
        const record = resolveDownload(
          request.downloadToken,
          context.identity.moduleId,
        );
        const fileName = request.suggestedFileName ?? record.fileName;
        try {
          await download(record.url, fileName, lifecycle.signal);
        } catch (error) {
          if (isLifecycleStale(lifecycle.generation)) {
            return fail(
              "swatch-card-download-expired",
              "The host bridge was closed during the download.",
            );
          }
          if (error instanceof WorkshopRpcHandlerError) throw error;
          return fail(
            "swatch-card-download-expired",
            "The swatch-card download is no longer available.",
            true,
          );
        }
        if (isLifecycleStale(lifecycle.generation)) {
          return fail(
            "swatch-card-download-expired",
            "The host bridge was closed during the download.",
          );
        }
        const response: SwatchCardDownloadResponse = {
          status: "triggered",
          fileName,
          mimeType: record.mimeType,
          sizeBytes: record.sizeBytes,
        };
        return response;
      }

      // Copy the validated bytes into a host-realm Uint8Array so the
      // top-level trusted document creates a same-origin `blob:` URL that
      // Electron's `isAllowedWorkshopDownload` accepts (no plugin-ID branch).
      const hostBytes = new Uint8Array(request.content.byteLength);
      hostBytes.set(new Uint8Array(request.content));
      let url: string;
      try {
        url = createObjectUrl(
          new Blob([hostBytes.buffer], { type: request.mimeType }),
        );
      } catch {
        return fail(
          "swatch-card-download-expired",
          "The swatch-card download is no longer available.",
          true,
        );
      }
      const lease: ClientDownloadLease = {
        url,
        timer: setTimeout(
          () => releaseClientDownload(lease),
          CLIENT_DOWNLOAD_URL_TTL_MS,
        ),
      };
      clientDownloadLeases.add(lease);
      try {
        await download(url, request.fileName, lifecycle.signal);
      } catch (error) {
        releaseClientDownload(lease);
        if (isLifecycleStale(lifecycle.generation)) {
          return fail(
            "swatch-card-download-expired",
            "The host bridge was closed during the download.",
          );
        }
        if (error instanceof WorkshopRpcHandlerError) throw error;
        return fail(
          "swatch-card-download-expired",
          "The swatch-card download is no longer available.",
          true,
        );
      }
      // A stale completion releases the lease instead of leaving bytes alive.
      if (isLifecycleStale(lifecycle.generation)) {
        releaseClientDownload(lease);
        return fail(
          "swatch-card-download-expired",
          "The host bridge was closed during the download.",
        );
      }
      const response: SwatchCardDownloadResponse = {
        status: "triggered",
        fileName: request.fileName,
        mimeType: request.mimeType,
        sizeBytes: request.content.byteLength,
      };
      return response;
    } finally {
      lifecycle.release();
    }
  };

  return {
    handlers: {
      "stackResult.read": stackResultRead,
      "swatchCard.generate": swatchCardGenerate,
      "swatchCard.download": swatchCardDownload,
    },
    activate(): void {
      disposed = false;
      lifecycleController = new AbortController();
    },
    dispose(): void {
      disposed = true;
      lifecycleGeneration += 1;
      lifecycleController.abort();
      for (const lease of [...clientDownloadLeases]) {
        releaseClientDownload(lease);
      }
      snapshots.clear();
      downloads.clear();
      generatingModules.clear();
    },
  };
}
