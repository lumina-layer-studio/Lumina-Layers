/**
 * Launcher -> Studio reverse bridge handler for `--new-from-image <UUID>`.
 * Degrades cleanly to a no-op in pure browser or standalone open-source mode.
 */

export interface NativeImageImportPayload {
  requestId: string;
  mode: "flat" | "cloisonne" | "vector";
  workId: string;
  nonce: string;
  filename: string;
  mimeType: string;
  format: string;
  sha256: string;
  bytes: Uint8Array;
}

export interface NativeLibraryBridge {
  ready(): Promise<{ managed: boolean; disabled?: boolean; mode?: string; libraryRoot: string }>;
  progress(requestId: string, state: "awaiting-user" | "opening"): Promise<boolean>;
  complete(
    requestId: string,
    state: "opened" | "cancelled" | "failed",
    detail?: { workId?: string; code?: string; error?: string }
  ): Promise<boolean>;
  onImageImport(listener: (payload: NativeImageImportPayload) => void): () => void;
}

export interface ImageImportHandlers {
  hasUnsavedChanges?: () => boolean;
  confirmDiscardUnsaved?: (payload: NativeImageImportPayload) => Promise<boolean>;
  /**
   * Optional unified guard wrapper (e.g. ProjectWorkspace's `guard`) so unsaved confirmation,
   * image decoding, and workspace replacement execute inside ONE mutually exclusive flow.
   */
  runProtectedImport?: (
    payload: NativeImageImportPayload,
    execute: () => Promise<{ workId?: string } | void>,
  ) => Promise<{ accepted: boolean; result?: { workId?: string } | void }>;
  openDraftFromImage: (payload: NativeImageImportPayload) => Promise<{ workId?: string } | void>;
}

function getNativeLibraryBridge(): NativeLibraryBridge | null {
  if (typeof window === "undefined") return null;
  const api = (window as unknown as { electronAPI?: { libraryBridge?: NativeLibraryBridge } }).electronAPI;
  return api?.libraryBridge ?? null;
}

/**
 * Subscribe to validated Launcher image-import requests and process them serially.
 * Returns a dispose function; in standalone browser mode returns a no-op function.
 */
export function attachLauncherImageImportBridge(
  handlers: ImageImportHandlers,
  bridgeOverride?: NativeLibraryBridge | null
): () => void {
  const bridge = bridgeOverride !== undefined ? bridgeOverride : getNativeLibraryBridge();
  if (!bridge) {
    return () => {};
  }

  let active = true;
  let serialQueue = Promise.resolve();

  const unsubscribe = bridge.onImageImport((payload) => {
    if (!active) return;
    serialQueue = serialQueue.catch(() => {}).then(async () => {
      if (!active) return;
      try {
        if (handlers.runProtectedImport) {
          if (handlers.hasUnsavedChanges?.()) {
            const awaitingAccepted = await bridge.progress(payload.requestId, "awaiting-user");
            if (awaitingAccepted === false) {
              return;
            }
          }
          let rejectedByHost = false;
          const outcome = await handlers.runProtectedImport(payload, async () => {
            const openingAccepted = await bridge.progress(payload.requestId, "opening");
            if (openingAccepted === false) {
              rejectedByHost = true;
              return undefined;
            }
            return handlers.openDraftFromImage(payload);
          });
          if (rejectedByHost) {
            return;
          }
          if (!outcome.accepted) {
            await bridge.complete(payload.requestId, "cancelled", {
              workId: payload.workId,
              code: "user_cancelled_unsaved",
            });
            return;
          }
          await bridge.complete(payload.requestId, "opened", {
            workId: outcome.result?.workId || payload.workId,
          });
          return;
        }

        if (handlers.hasUnsavedChanges?.()) {
          const awaitingAccepted = await bridge.progress(payload.requestId, "awaiting-user");
          if (awaitingAccepted === false) {
            return;
          }
          const approved = handlers.confirmDiscardUnsaved
            ? await handlers.confirmDiscardUnsaved(payload)
            : false;
          if (!approved) {
            await bridge.complete(payload.requestId, "cancelled", {
              workId: payload.workId,
              code: "user_cancelled_unsaved",
            });
            return;
          }
        }
        const openingAccepted = await bridge.progress(payload.requestId, "opening");
        if (openingAccepted === false) {
          return;
        }
        const result = await handlers.openDraftFromImage(payload);
        await bridge.complete(payload.requestId, "opened", {
          workId: result?.workId || payload.workId,
        });
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        await bridge.complete(payload.requestId, "failed", {
          workId: payload.workId,
          code: "draft_init_failed",
          error: message,
        });
      }
    });
  });

  void bridge.ready().catch(() => {});

  return () => {
    active = false;
    unsubscribe();
  };
}
