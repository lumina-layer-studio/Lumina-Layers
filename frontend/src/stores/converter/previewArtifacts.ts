import {
  type GlbStatusResponse,
  GLB_STATUS_TIMEOUT_MS,
  fetchLayerImages as apiFetchLayerImages,
  getGlbStatus as apiGetGlbStatus,
  rebuildVectorPreviewRenderer as apiRebuildVectorPreviewRenderer,
} from "../../api/converter";
import axios from "axios";
import { converterFailure, extractApiErrorMeta } from "../../api/errorDetails";
import { postClientLog, summarizeErrorForLog } from "../../utils/clientLog";
import { normalizeResourceUrl } from "../../utils/resourceUrl";
import { resolveVectorPreviewRenderer } from "../../utils/vectorPreviewRenderer";
import { useSettingsStore } from "../settingsStore";
import type { ConverterActions, ConverterState } from "./types";

const DEFAULT_PUZZLE_LAYOUT_SEED = 0;

export function buildLayerImagesSourceKey(
  state: Pick<
    ConverterState,
    "sessionId" | "previewGlbUrl" | "previewBaseImageUrl" | "previewImageUrl"
  >,
): string | null {
  if (!state.sessionId) {
    return null;
  }

  return [
    state.sessionId,
    state.previewGlbUrl ?? "",
    state.previewBaseImageUrl ?? state.previewImageUrl ?? "",
  ].join("|");
}

export function buildPuzzlePreviewSourceKey(
  state: Pick<
    ConverterState,
    | "sessionId"
    | "previewGlbUrl"
    | "previewBaseImageUrl"
    | "previewImageUrl"
    | "previewPixelWidth"
    | "previewPixelHeight"
  >,
): string | null {
  if (!state.sessionId) {
    return null;
  }

  return [
    state.sessionId,
    state.previewGlbUrl ?? "",
    state.previewBaseImageUrl ?? state.previewImageUrl ?? "",
    state.previewPixelWidth ?? "",
    state.previewPixelHeight ?? "",
  ].join("|");
}

export const DEFAULT_LAYER_IMAGES_STATE = {
  layerImages: [] as { layer_index: number; name: string; url: string }[],
  layerImagesLoading: false,
  layerImagesOpen: false,
  layerImagesSourceKey: null as string | null,
  layerImagesExpiredSourceKey: null as string | null,
};

export const DEFAULT_PUZZLE_PREVIEW_STATE = {
  puzzleOverlayUrl: null,
  puzzleWarnings: [] as string[],
  puzzleResolvedRows: null,
  puzzleResolvedCols: null,
  puzzleResolvedPieceCount: null,
  puzzleDerivedPieceWidthMm: null,
  puzzleDerivedPieceHeightMm: null,
};

export function buildPuzzlePreviewParams(
  state: Pick<
    ConverterState,
    | "target_height_mm"
    | "puzzleStyle"
    | "puzzleSizingMode"
    | "pieceWidthMm"
    | "pieceHeightMm"
    | "puzzleRows"
    | "puzzleCols"
    | "targetPieceCount"
    | "connectorStyle"
    | "labelsEnabled"
    | "engraveBackLabels"
    | "irregularityStrength"
    | "minNeckWidthMm"
  >,
) {
  return {
    target_height_mm: state.target_height_mm,
    puzzle_style: state.puzzleStyle,
    sizing_mode: state.puzzleSizingMode,
    piece_width_mm: state.pieceWidthMm,
    piece_height_mm: state.pieceHeightMm,
    rows: state.puzzleRows,
    cols: state.puzzleCols,
    target_piece_count: state.targetPieceCount,
    seed: DEFAULT_PUZZLE_LAYOUT_SEED,
    connector_style: state.connectorStyle,
    labels_enabled: state.labelsEnabled,
    engrave_back_labels: false,
    irregularity_strength: state.irregularityStrength,
    min_neck_width_mm: state.minNeckWidthMm,
  } as const;
}

// ========== Async segmented-GLB polling ==========
//
// The backend replace endpoints (replace-color, region-replace and their
// batch variants, apply-recipe-override, reset-replacements) now return
// ``preview_glb_url: null`` immediately and rebuild the segmented GLB on
// a background thread — this dropped the typical ``/region-replace``
// latency from ~45 s to ~10 s for 6 Mpix images. The frontend therefore
// has to poll ``/api/convert/glb-status/{sid}`` after every replace to
// pick up the new GLB URL once the worker finishes.
// 由于 replace 端点改为异步生成 GLB，前端需要在每次 replace 后轮询
// /glb-status，拿到新 URL 后再刷新 3D 预览（previewGlbUrl）。
const GLB_POLL_INTERVAL_MS = 500;

// Monotonic token used by every poll loop; starting a new poll or
// changing sessionId bumps this so any older loop exits on its next tick.
// 单调递增的 token：新轮询/切换 session 都会自增，旧循环下一轮检测到 token
// 变了就退出，避免多路 polling 互相覆盖 previewGlbUrl。
let _glbPollSequence = 0;

let _vectorRendererRequestSequence = 0;

let _vectorRendererRequestQueue: Promise<void> = Promise.resolve();

function glbPollRetryDelay(error: unknown, delayMs: number): number | null {
  if (!axios.isAxiosError(error) || axios.isCancel(error)) return null;
  const status = error.response?.status;
  if (status != null && ![408, 429, 502, 503, 504].includes(status)) return null;
  if (status == null && !["ERR_NETWORK", "ECONNRESET", "ECONNABORTED", "ETIMEDOUT"].includes(error.code ?? "")) return null;
  const headers = error.response?.headers ?? {};
  const value = Object.entries(headers).find(([name]) => name.toLowerCase() === "retry-after")?.[1];
  if (value != null) {
    const seconds = Number(value);
    const requestedDelay = Number.isFinite(seconds) ? seconds * 1000 : Date.parse(String(value)) - Date.now();
    // Browser timers overflow beyond a signed 32-bit delay and fire immediately.
    if (Number.isFinite(requestedDelay)) return Math.max(delayMs, Math.min(requestedDelay, 2_147_483_647));
  }
  return delayMs;
}

function _startGlbStatusPolling(
  sessionId: string,
  applyGlbResult: (
    url: string,
    status: GlbStatusResponse,
  ) => void,
  getCurrentSessionId: () => string | null,
  onFailure: (error: unknown) => void,
  expectedJobToken?: string,
): void {
  _glbPollSequence += 1;
  const mySeq = _glbPollSequence;
  let retryDelayMs = GLB_POLL_INTERVAL_MS;
  let retrying = false;
  const tick = async (): Promise<void> => {
    // Lost-focus guard: if a newer poll started or the user switched sessions,
    // exit silently. A local build remains pending until it completes, fails,
    // or the user starts a newer request.
    // 仅在新轮询或 session 切换时退出；本地计算持续到完成、失败或被新请求替代。
    if (_glbPollSequence !== mySeq) return;
    if (getCurrentSessionId() !== sessionId) return;

    try {
      const status = await apiGetGlbStatus(sessionId, {
        expectedJobToken,
        isCurrent: () => _glbPollSequence === mySeq && getCurrentSessionId() === sessionId,
      });
      // Re-check all guards after the awaited round-trip: another replace
      // may have scheduled a newer build while we waited, and its token
      // will surface via the next poll started by that replace — we must
      // not race it by writing stale state here.
      // 网络往返后再次校验，避免把中途被覆盖的旧 URL 写进 state。
      if (_glbPollSequence !== mySeq) return;
      if (getCurrentSessionId() !== sessionId) return;
      retryDelayMs = GLB_POLL_INTERVAL_MS;
      retrying = false;

      const isExpectedJob = expectedJobToken === undefined || status.job_token === expectedJobToken;
      if (isExpectedJob && status.status === "ready" && status.glb_url) {
        const normalized = normalizeResourceUrl(status.glb_url);
        if (normalized) {
          applyGlbResult(normalized, status);
        }
        return;
      }
      if (isExpectedJob && status.status === "error") {
        // GLB build failed but the 2D preview already updated; keep the
        // old 3D preview rather than surfacing a modal — the user can
        // retry via any replace action to re-trigger a build.
        // GLB 生成失败时不弹错；2D 已可用，旧 3D 继续显示，再次替换即重试。
        postClientLog("converter: glb async build failed", {
          scope: "converter",
          phase: "glb-error",
          details: { session_id: sessionId, error: status.error },
        });
        return;
      }
      // Pending, idle, or a snapshot from before the acknowledged job.
      window.setTimeout(() => {
        void tick();
      }, GLB_POLL_INTERVAL_MS);
    } catch (err) {
      if (_glbPollSequence !== mySeq || getCurrentSessionId() !== sessionId) return;
      const token = axios.isAxiosError(err) ? err.response?.data?.detail?.job_token : null;
      if (expectedJobToken && token && token !== expectedJobToken) {
        window.setTimeout(() => { void tick(); }, GLB_POLL_INTERVAL_MS);
        return;
      }
      const meta = extractApiErrorMeta(err);
      const transientRead = !token && [502, 503, 504].includes(meta.statusCode ?? 0);
      const delay = glbPollRetryDelay(err, retryDelayMs);
      if (!transientRead && (meta.code || (meta.statusCode != null && (token || delay === null)))) {
        onFailure(err);
        return;
      }
      if (!retrying) {
        postClientLog("converter: glb poll network error", {
          scope: "converter",
          phase: "glb-poll-error",
          details: { session_id: sessionId, error: summarizeErrorForLog(err) },
        });
      }
      // A transport interruption does not cancel the existing backend job.
      // Keep observing it; only terminal errors or owner changes end the poll.
      if (delay != null) {
        retrying = true;
        retryDelayMs = Math.min(retryDelayMs * 2, GLB_STATUS_TIMEOUT_MS);
        window.setTimeout(() => { void tick(); }, delay);
      } else if (extractApiErrorMeta(err).code) {
        onFailure(err);
      }
    }
  };

  window.setTimeout(() => {
    void tick();
  }, GLB_POLL_INTERVAL_MS);
}

export function cancelDerivedPreviewWork(): void {
  _glbPollSequence += 1;
  _vectorRendererRequestSequence += 1;
}

/** Once a fresh session is visible, honor renderer changes made while its preview was in flight. */
export function startPublishedPreviewGlb(state: ConverterState & ConverterActions, submittedSmooth: boolean): void {
  const latestSmooth = useSettingsStore.getState().enableSmoothVectorPreview;
  if (latestSmooth !== submittedSmooth && resolveVectorPreviewRenderer(state, latestSmooth)) {
    void state.rebuildVectorPreviewRenderer(latestSmooth);
  } else if (!state.previewGlbUrl) {
    state._pollAsyncGlb();
  }
}

export function createDerivedPreviewActions(
  set: (partial: Partial<ConverterState>) => void,
  _get: () => ConverterState & ConverterActions,
): Pick<ConverterActions, "setPreviewGlbUrl" | "_pollAsyncGlb" | "rebuildVectorPreviewRenderer" | "fetchLayerImages" | "resetLayerImages" | "setLayerImagesOpen"> {
  let layerRequest = 0;
  return {
    // --- GLB 预览 ---
    setPreviewGlbUrl: (url: string | null) => set({ previewGlbUrl: url }),
    _pollAsyncGlb: (expectedJobToken) => {
      const sid = _get().sessionId;
      if (!sid) return;
      _startGlbStatusPolling(
        sid,
        (url, status) =>
          set({
            previewGlbUrl: url,
            previewGlbRender: status.renderer
              ? { url, renderer: status.renderer, fallbackReason: status.fallback_reason ?? null }
              : null,
            modelUrl: null,
            ...(status.color_contours ? { colorContours: status.color_contours } : {}),
          }),
        () => _get().sessionId,
        (error) => set(converterFailure(error)),
        expectedJobToken,
      );
    },
    rebuildVectorPreviewRenderer: async (
      enableSmoothVectorPreview: boolean,
    ) => {
      const requested = _get();
      const preferenceMatches = () =>
        useSettingsStore.getState().enableSmoothVectorPreview === enableSmoothVectorPreview;
      if (
        !requested.sessionId ||
        !preferenceMatches() ||
        resolveVectorPreviewRenderer(
          requested,
          enableSmoothVectorPreview,
        ) === null
      ) {
        return;
      }

      const sessionId = requested.sessionId;
      const previewRevision = requested.previewRequestRevision;
      const sequence = ++_vectorRendererRequestSequence;
      // Invalidate any outstanding GET as soon as the user changes the renderer.
      const pollSequence = ++_glbPollSequence;
      const isCurrentRequest = (state: ConverterState) =>
        sequence === _vectorRendererRequestSequence &&
        state.sessionId === sessionId &&
        state.previewRequestRevision === previewRevision &&
        preferenceMatches();
      const runRequest = async (): Promise<void> => {
        if (!isCurrentRequest(_get())) return;
        try {
          const response = await apiRebuildVectorPreviewRenderer(
            sessionId,
            enableSmoothVectorPreview,
          );
          const latest = _get();
          if (!isCurrentRequest(latest) || response.session_id !== sessionId) {
            return;
          }
          // A concurrent edit can publish a newer job before this POST returns.
          latest._pollAsyncGlb(pollSequence === _glbPollSequence ? response.job_token : undefined);
        } catch (error) {
          const latest = _get();
          if (!isCurrentRequest(latest)) return;
          postClientLog("converter: vector renderer rebuild failed", {
            scope: "converter",
            phase: "vector-renderer-rebuild",
            details: {
              session_id: sessionId,
              error: summarizeErrorForLog(error),
            },
          });
          // The server may have accepted the rebuild even if its reply was lost.
          latest._pollAsyncGlb();
        }
      };

      const queuedRequest = _vectorRendererRequestQueue.then(
        runRequest,
        runRequest,
      );
      _vectorRendererRequestQueue = queuedRequest.catch(() => undefined);
      await queuedRequest;
    },
    // --- 分层预览 ---
    fetchLayerImages: async (previewSourceKey) => {
      const currentState = _get();
      const requestedSourceKey =
        previewSourceKey ?? buildLayerImagesSourceKey(currentState);
      if (!currentState.sessionId || !requestedSourceKey) return;
      const requestedSessionId = currentState.sessionId;
      const request = ++layerRequest;
      const shouldClearStaleLayers =
        currentState.layerImages.length > 0 &&
        currentState.layerImagesSourceKey !== requestedSourceKey;
      const shouldClearLayerError =
        currentState.layerImagesExpiredSourceKey !== null ||
        currentState.errorMeta?.stage === "layer_images";

      set({
        ...(shouldClearStaleLayers ? DEFAULT_LAYER_IMAGES_STATE : {}),
        layerImagesLoading: true,
        ...(shouldClearLayerError ? { error: null } : {}),
      });
      try {
        const res = await apiFetchLayerImages(requestedSessionId);
        if (request !== layerRequest) return;
        const latestState = _get();
        if (
          latestState.sessionId !== requestedSessionId ||
          res.session_id !== requestedSessionId ||
          buildLayerImagesSourceKey(latestState) !== requestedSourceKey
        ) {
          set({ layerImagesLoading: false });
          return;
        }
        const clearResolvedLayerError =
          latestState.layerImagesExpiredSourceKey !== null ||
          latestState.errorMeta?.stage === "layer_images";
        set({
          layerImages: res.layers,
          layerImagesLoading: false,
          layerImagesOpen: true,
          layerImagesSourceKey: requestedSourceKey,
          layerImagesExpiredSourceKey: null,
          ...(clearResolvedLayerError ? { error: null } : {}),
        });
      } catch (e) {
        if (request !== layerRequest) return;
        if (buildLayerImagesSourceKey(_get()) !== requestedSourceKey) {
          set({ layerImagesLoading: false });
          return;
        }
        const failure = converterFailure(e);
        if (failure.errorMeta.action === "rerun_preview" || failure.errorMeta.statusCode === 404) {
          set({ ...DEFAULT_LAYER_IMAGES_STATE, layerImagesExpiredSourceKey: requestedSourceKey, ...failure });
        } else {
          console.error("fetchLayerImages failed:", e);
          set({ layerImagesLoading: false, ...failure });
        }
      }
    },
    resetLayerImages: () => {
      ++layerRequest;
      set({ ...DEFAULT_LAYER_IMAGES_STATE });
    },
    setLayerImagesOpen: (open: boolean) => set({ layerImagesOpen: open }),
  };
}

export function normalizeStoreResourceUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  return normalizeResourceUrl(url) ?? url ?? null;
}
