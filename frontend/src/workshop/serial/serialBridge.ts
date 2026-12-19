import {
  HELLO_BAUD_RATE,
  HELLO_TIMEOUT_MS,
  MAX_HELLO_TOTAL_BYTES,
  HelloStreamDecoder,
  createHelloChallenge,
  encodeHelloRequest,
} from "./helloProtocol";
import type {
  DesktopSerialIpcBridge,
  HelloProbeOutcome,
  SerialErrorCode,
  SerialLeaseEvent,
  SerialLeaseHandle,
  SerialTransportKind,
} from "./types";
import {
  WebSerialLeaseController,
  classifyWebSerialError,
  isWebSerialSupported,
  requestWebSerialPortDirect,
} from "./webSerialAdapter";

const DEFAULT_HANDOFF_HOLD_MS = 15000;
const DEFAULT_CONFLICT_WINDOW_MS = 25;
const DEFAULT_PARTIAL_FRAME_MAX_WAIT_MS = 200;
const HOST_PROBE_OWNER_ID = "host.hardware-probe";

function getDesktopSerialBridge(): DesktopSerialIpcBridge | null {
  if (typeof window === "undefined") return null;
  const api = (window as unknown as { electronAPI?: { serial?: DesktopSerialIpcBridge } }).electronAPI;
  return api?.serial ?? null;
}

function concatChunks(chunks: readonly Uint8Array[]): Uint8Array {
  const total = chunks.reduce((acc, c) => acc + c.byteLength, 0);
  if (total === 0) return new Uint8Array(0);
  const out = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return out;
}

class DesktopSerialLeaseHandle implements SerialLeaseHandle {
  public readonly transport: SerialTransportKind = "desktop-native";
  private readonly bridge: DesktopSerialIpcBridge;
  private readonly listeners = new Set<(event: SerialLeaseEvent) => void>();
  private readonly pendingChunks: Uint8Array[] = [];
  private readonly lateOldChannelChunks: Uint8Array[] = [];
  private pendingBytes = 0;
  private unsubscribeIpc: (() => void) | null = null;
  private needsResume: boolean;
  private resuming = false;
  private postResumeLiveQueue: Uint8Array[] = [];
  private open = true;
  private _leaseId: string;
  private _ownerInstanceId: string;
  private _generation: number;
  private readonly _displayLabel: string;

  constructor(
    bridge: DesktopSerialIpcBridge,
    leaseId: string,
    ownerInstanceId: string,
    generation: number,
    displayLabel: string,
    needsResume = false,
    lateOldChannelChunks: Uint8Array[] = [],
  ) {
    this.bridge = bridge;
    this._leaseId = leaseId;
    this._ownerInstanceId = ownerInstanceId;
    this._generation = generation;
    this._displayLabel = displayLabel;
    this.needsResume = needsResume;
    if (lateOldChannelChunks.length > 0) {
      this.lateOldChannelChunks.push(...lateOldChannelChunks);
    }

    this.unsubscribeIpc = bridge.subscribeLease(this._leaseId, (payload) => {
      if (payload.type === "data" && payload.data) {
        const bytes = payload.data instanceof Uint8Array
          ? payload.data
          : new Uint8Array(payload.data);
        if (this.listeners.size === 0) {
          if (this.pendingBytes + bytes.byteLength > MAX_HELLO_TOTAL_BYTES) {
            this.open = false;
            this.cleanupIpc();
            void this.bridge.close(this._leaseId).catch(() => {});
            return;
          }
          this.pendingChunks.push(new Uint8Array(bytes));
          this.pendingBytes += bytes.byteLength;
        } else if (this.resuming && this.lateOldChannelChunks.length > 0) {
          // Wait until resumeLease flushes main's pre-handoff queue (abc, def) and
          // lateOldChannelChunks (ghi) before delivering live post-resume chunks (jkl).
          this.emit({ type: "data", data: bytes });
        } else {
          this.emit({ type: "data", data: bytes });
        }
      } else if (payload.type === "closed") {
        this.open = false;
        this.cleanupIpc();
        this.emit({ type: "closed", reason: payload.reason || "port_closed" });
      } else if (payload.type === "error") {
        this.open = false;
        this.cleanupIpc();
        this.emit({ type: "error", error: payload.error || "serial_write_failed" });
      }
    });
  }

  get leaseId(): string {
    return this._leaseId;
  }
  get ownerInstanceId(): string {
    return this._ownerInstanceId;
  }
  get generation(): number {
    return this._generation;
  }
  get displayLabel(): string {
    return this._displayLabel;
  }
  get isOpen(): boolean {
    return this.open;
  }

  private emit(event: SerialLeaseEvent): void {
    for (const listener of Array.from(this.listeners)) {
      try {
        listener(event);
      } catch {
        // Isolate subscriber errors.
      }
    }
  }

  private cleanupIpc(): void {
    this.unsubscribeIpc?.();
    this.unsubscribeIpc = null;
  }

  async write(bytes: Uint8Array, signal?: AbortSignal): Promise<void> {
    if (!this.open) throw new Error("invalid_lease");
    if (signal?.aborted) throw new Error("serial_operation_timeout");
    if (signal) {
      await new Promise<void>((resolve, reject) => {
        const onAbort = () => reject(new Error("serial_operation_timeout"));
        signal.addEventListener("abort", onAbort, { once: true });
        this.bridge.write(this._leaseId, bytes).then(
          (res) => {
            signal.removeEventListener("abort", onAbort);
            if (res.status !== "ok") {
              reject(new Error(res.error || "serial_write_failed"));
            } else {
              resolve();
            }
          },
          (err) => {
            signal.removeEventListener("abort", onAbort);
            reject(err);
          },
        );
      });
      return;
    }
    const res = await this.bridge.write(this._leaseId, bytes);
    if (res.status !== "ok") {
      throw new Error(res.error || "serial_write_failed");
    }
  }

  subscribe(listener: (event: SerialLeaseEvent) => void): () => void {
    this.listeners.add(listener);
    if (this.pendingChunks.length > 0) {
      const queued = this.pendingChunks.splice(0);
      this.pendingBytes = 0;
      queueMicrotask(() => {
        if (!this.open) return;
        for (const chunk of queued) {
          this.emit({ type: "data", data: chunk });
        }
      });
    }
    if (this.needsResume) {
      this.needsResume = false;
      this.resuming = true;
      void this.bridge.resumeLease(this._leaseId)
        .catch(() => {})
        .finally(() => {
          this.resuming = false;
          if (!this.open) return;
          if (this.lateOldChannelChunks.length > 0) {
            const late = this.lateOldChannelChunks.splice(0);
            for (const chunk of late) {
              this.emit({ type: "data", data: chunk });
            }
          }
          if (this.postResumeLiveQueue.length > 0) {
            const live = this.postResumeLiveQueue.splice(0);
            for (const chunk of live) {
              this.emit({ type: "data", data: chunk });
            }
          }
        });
    } else if (this.lateOldChannelChunks.length > 0) {
      const late = this.lateOldChannelChunks.splice(0);
      queueMicrotask(() => {
        if (!this.open) return;
        for (const chunk of late) {
          this.emit({ type: "data", data: chunk });
        }
      });
    }
    return () => {
      this.listeners.delete(listener);
    };
  }

  async close(): Promise<void> {
    if (!this.open) return;
    this.open = false;
    this.cleanupIpc();
    this.pendingChunks.length = 0;
    this.lateOldChannelChunks.length = 0;
    this.postResumeLiveQueue.length = 0;
    this.pendingBytes = 0;
    try {
      await this.bridge.close(this._leaseId);
    } finally {
      this.listeners.clear();
    }
  }

  async handoffTo(nextOwnerInstanceId: string, trailingBytes?: Uint8Array): Promise<SerialLeaseHandle> {
    if (!this.open) throw new Error("lease_not_open");
    // Step 1: Pause emission on the old handle in main process so new worker bytes
    // buffer in main's handoffQueue. Drain in-flight IPC events on the old channel.
    if (typeof this.bridge.pauseLease === "function") {
      const paused = await this.bridge.pauseLease(this._leaseId);
      if (paused.status !== "ok") {
        throw new Error(paused.error || "lease_not_open");
      }
      await new Promise<void>((resolve) => setTimeout(resolve, 0));
    }

    // Step 2: Drain all buffered chunks collected before handoff IPC.
    const preHandoffChunks = this.pendingChunks.splice(0);
    this.pendingBytes = 0;
    const combinedTrailing = concatChunks([
      ...(trailingBytes && trailingBytes.byteLength > 0 ? [trailingBytes] : []),
      ...preHandoffChunks,
    ]);
    const res = await this.bridge.handoff(this._leaseId, {
      nextOwnerInstanceId,
      trailingBytes: combinedTrailing.byteLength > 0 ? combinedTrailing : undefined,
    });
    if (res.status !== "ok" || !res.leaseHandle) {
      throw new Error(res.error || "invalid_lease");
    }
    // Step 3: Preserve any late in-flight chunks that arrived on the old channel
    // while `await this.bridge.handoff(...)` was pending (never drop them!).
    const lateOldChannelChunks = this.pendingChunks.splice(0);
    this.open = false;
    this.cleanupIpc();
    this.pendingBytes = 0;
    this.listeners.clear();
    // New handle subscribes to the scoped channel first and calls resumeLease() once the new owner subscribes.
    return new DesktopSerialLeaseHandle(
      this.bridge,
      res.leaseHandle,
      res.ownerInstanceId || nextOwnerInstanceId,
      res.generation ?? this._generation + 1,
      res.displayLabel || this._displayLabel,
      true,
      lateOldChannelChunks,
    );
  }
}

export class WorkshopSerialCoordinator {
  private webGeneration = 0;
  private readonly activeWebControllers = new Map<string, Set<WebSerialLeaseController>>();

  async detectTransport(): Promise<{ transport: SerialTransportKind; error?: SerialErrorCode }> {
    const desktop = getDesktopSerialBridge();
    if (desktop) {
      const status = await desktop.status();
      if (status.status === "ready" || status.status === "uninitialized") {
        return { transport: "desktop-native" };
      }
      if (status.error === "serial_binding_missing") {
        return { transport: "unavailable", error: "serial_binding_missing" };
      }
      return { transport: "unavailable", error: "serial_open_failed" };
    }
    if (isWebSerialSupported()) {
      return { transport: "web-serial" };
    }
    return { transport: "unavailable", error: "browser_unsupported" };
  }

  /**
   * Direct connection for "Known plugin, connect directly" (skips hello probing completely).
   */
  async connectDirect(
    ownerInstanceId: string,
    options: { baudRate?: number } = {},
  ): Promise<
    | { status: "connected"; lease: SerialLeaseHandle }
    | { status: "cancelled" }
    | { status: "error"; error: SerialErrorCode }
  > {
    const baudRate = options.baudRate ?? HELLO_BAUD_RATE;
    const desktop = getDesktopSerialBridge();
    if (desktop) {
      const req = ownerInstanceId === HOST_PROBE_OWNER_ID && typeof desktop.requestProbeLease === "function"
        ? await desktop.requestProbeLease()
        : ownerInstanceId !== HOST_PROBE_OWNER_ID && typeof desktop.requestPluginLease === "function"
          ? await desktop.requestPluginLease(ownerInstanceId)
          : typeof desktop.requestLease === "function"
            ? await desktop.requestLease(ownerInstanceId)
            : { status: "error", error: "serial_owner_unauthorized" };
      if (req.status === "cancelled") return { status: "cancelled" };
      if (req.status === "busy") return { status: "error", error: "serial_port_busy" };
      if (req.status !== "leased" || !req.leaseHandle) {
        return { status: "error", error: (req.error as SerialErrorCode) || "serial_open_failed" };
      }
      const opened = await desktop.open(req.leaseHandle, { baudRate });
      if (opened.status !== "ok") {
        await desktop.close(req.leaseHandle).catch(() => {});
        return { status: "error", error: (opened.error as SerialErrorCode) || "serial_open_failed" };
      }
      return {
        status: "connected",
        lease: new DesktopSerialLeaseHandle(
          desktop,
          req.leaseHandle,
          ownerInstanceId,
          req.generation ?? 1,
          req.displayLabel || "Serial Device",
        ),
      };
    }

    // Browser Web Serial path: call requestPort() directly inside user gesture.
    const requested = await requestWebSerialPortDirect();
    if (!requested.ok) {
      if (requested.error === "user_cancelled") return { status: "cancelled" };
      return { status: "error", error: requested.error };
    }
    this.webGeneration += 1;
    const controller = new WebSerialLeaseController(requested.port, ownerInstanceId, this.webGeneration, {
      onOwnerChanged: (prevOwner, nextOwner, ctrl) => {
        this.transferWebControllerOwner(prevOwner, nextOwner, ctrl);
      },
    });
    try {
      await controller.openPort(baudRate);
    } catch (err) {
      await controller.closePort("open_failed");
      return { status: "error", error: classifyWebSerialError(err) };
    }
    this.trackWebController(ownerInstanceId, controller);
    return { status: "connected", lease: controller.createHandle() };
  }

  /**
   * On-demand single-shot `hello` hardware identification after explicit user port selection.
   * Zero background scanning, zero retries, bounded 1 KiB/frame, 8 KiB total, strict 3s timeout.
   */
  async identifyHardwareOnDemand(options: {
    probeOwnerId?: string;
    signal?: AbortSignal;
    timeoutMs?: number;
    handoffHoldMs?: number;
    conflictWindowMs?: number;
    partialFrameMaxWaitMs?: number;
  } = {}): Promise<HelloProbeOutcome> {
    const probeOwnerId = options.probeOwnerId ?? HOST_PROBE_OWNER_ID;
    const timeoutMs = options.timeoutMs ?? HELLO_TIMEOUT_MS;
    const handoffHoldMs = options.handoffHoldMs ?? DEFAULT_HANDOFF_HOLD_MS;
    const conflictWindowMs = options.conflictWindowMs ?? DEFAULT_CONFLICT_WINDOW_MS;
    const partialFrameMaxWaitMs = Math.max(
      conflictWindowMs,
      options.partialFrameMaxWaitMs ?? DEFAULT_PARTIAL_FRAME_MAX_WAIT_MS,
    );

    const conn = await this.connectDirect(probeOwnerId, { baudRate: HELLO_BAUD_RATE });
    if (conn.status === "cancelled") return { status: "cancelled" };
    if (conn.status === "error") return { status: "error", error: conn.error };

    const lease = conn.lease;
    const challenge = createHelloChallenge();
    const decoder = new HelloStreamDecoder(challenge);
    const frameBytes = encodeHelloRequest(challenge);
    const probeAbort = new AbortController();

    return new Promise<HelloProbeOutcome>((resolve) => {
      let settled = false;
      let timer: ReturnType<typeof setTimeout> | null = null;
      let conflictTimer: ReturnType<typeof setTimeout> | null = null;
      let unsub: (() => void) | null = null;
      let matchedIdentity: { deviceModel: string; pluginIdHint: string | null } | null = null;
      let partialFrameDeadlineAt = 0;
      const trailingChunks: Uint8Array[] = [];

      const scheduleConflictCheck = (delayMs: number) => {
        if (conflictTimer) clearTimeout(conflictTimer);
        conflictTimer = setTimeout(() => {
          conflictTimer = null;
          if (settled || !matchedIdentity) return;
          if (decoder.hasPendingPartialProtocolFrame()) {
            const remainingMs = partialFrameDeadlineAt - Date.now();
            if (remainingMs > 0) {
              scheduleConflictCheck(Math.min(conflictWindowMs, remainingMs));
              return;
            }
            // A second protocol frame started arriving after the first ACK and did not
            // finish within the bounded wait window: fail closed as conflicting_response
            // and close the port instead of committing or leaking partial bytes.
            finishAndClose({ status: "unidentified", reason: "conflicting_response" });
            return;
          }
          commitIdentified();
        }, delayMs);
      };

      const finishAndClose = (outcome: HelloProbeOutcome) => {
        if (settled) return;
        settled = true;
        if (timer) clearTimeout(timer);
        if (conflictTimer) clearTimeout(conflictTimer);
        probeAbort.abort();
        unsub?.();
        options.signal?.removeEventListener("abort", onAbort);
        void lease.close().finally(() => resolve(outcome));
      };

      const commitIdentified = () => {
        if (settled || !matchedIdentity) return;
        settled = true;
        if (timer) clearTimeout(timer);
        if (conflictTimer) clearTimeout(conflictTimer);
        unsub?.();
        options.signal?.removeEventListener("abort", onAbort);

        const finalIdentity = matchedIdentity;
        const initialTrailing = concatChunks(trailingChunks);
        let handedOff = false;
        let released = false;
        const holdTimer = setTimeout(() => {
          if (!handedOff && !released) {
            released = true;
            void lease.close();
          }
        }, handoffHoldMs);

        resolve({
          status: "identified",
          identity: finalIdentity,
          displayLabel: lease.displayLabel,
          handoffTo: async (nextOwnerInstanceId: string) => {
            if (handedOff || released) {
              throw new Error("invalid_lease");
            }
            let nextHandle: SerialLeaseHandle;
            if (lease instanceof DesktopSerialLeaseHandle) {
              nextHandle = await lease.handoffTo(nextOwnerInstanceId, initialTrailing);
            } else {
              const webLease = lease as unknown as {
                handoffTo?: (nextOwner: string, trailing?: Uint8Array) => SerialLeaseHandle;
              };
              if (typeof webLease.handoffTo !== "function") {
                throw new Error("invalid_lease");
              }
              nextHandle = webLease.handoffTo(nextOwnerInstanceId, initialTrailing);
            }
            // Only mark handed off and clear holdTimer AFTER handoff succeeds!
            handedOff = true;
            clearTimeout(holdTimer);
            return nextHandle;
          },
          release: async () => {
            if (released || handedOff) return;
            released = true;
            clearTimeout(holdTimer);
            await lease.close();
          },
        });
      };

      const onAbort = () => finishAndClose({ status: "cancelled" });
      if (options.signal?.aborted) {
        finishAndClose({ status: "cancelled" });
        return;
      }
      options.signal?.addEventListener("abort", onAbort, { once: true });

      unsub = lease.subscribe((ev) => {
        if (settled) return;
        if (ev.type === "closed") {
          if (matchedIdentity) {
            if (decoder.hasPendingPartialProtocolFrame()) {
              finishAndClose({ status: "unidentified", reason: "conflicting_response" });
              return;
            }
            commitIdentified();
            return;
          }
          finishAndClose({ status: "unidentified", reason: "no_response" });
          return;
        }
        if (ev.type === "error") {
          finishAndClose({ status: "error", error: (ev.error as SerialErrorCode) || "serial_open_failed" });
          return;
        }
        if (ev.type === "data") {
          const alreadyMatched = matchedIdentity !== null;
          const step = decoder.feed(ev.data);
          if (step.status === "error") {
            finishAndClose({ status: "unidentified", reason: step.reason });
            return;
          }
          if (step.status === "identified") {
            if (!alreadyMatched) {
              matchedIdentity = step.identity;
              if (step.trailingBytes.byteLength > 0) {
                trailingChunks.push(step.trailingBytes);
              }
              if (timer) {
                clearTimeout(timer);
                timer = null;
              }
              // Keep listening briefly to catch cross-chunk conflicting hello_ack frames
              // before committing and unsubscribing; if a partial `{...` frame has started,
              // extend up to bounded `partialFrameMaxWaitMs` so it finishes before commit.
              partialFrameDeadlineAt = Date.now() + partialFrameMaxWaitMs;
              scheduleConflictCheck(conflictWindowMs);
            } else if (ev.data.byteLength > 0) {
              // Non-conflicting trailing business data arriving during conflict window: preserve in order.
              trailingChunks.push(new Uint8Array(ev.data));
            }
          }
        }
      });

      timer = setTimeout(() => {
        finishAndClose({ status: "unidentified", reason: "no_response" });
      }, timeoutMs);

      // Send ONE single UTF-8 JSONL hello frame, no retries; bound by probeAbort.signal.
      void lease.write(frameBytes, probeAbort.signal).catch((err) => {
        if (settled) return;
        const code = err instanceof Error ? (err.message as SerialErrorCode) : "serial_write_failed";
        if (code === "serial_operation_timeout") {
          finishAndClose({ status: "unidentified", reason: "no_response" });
        } else {
          finishAndClose({ status: "error", error: code });
        }
      });
    });
  }

  async releaseOwnerLeases(ownerInstanceId: string): Promise<void> {
    const desktop = getDesktopSerialBridge();
    if (desktop) {
      if (ownerInstanceId === HOST_PROBE_OWNER_ID && typeof desktop.releaseProbeLeases === "function") {
        await desktop.releaseProbeLeases().catch(() => {});
      } else if (typeof desktop.releaseOwner === "function") {
        await desktop.releaseOwner(ownerInstanceId).catch(() => {});
      }
    }
    const controllers = this.activeWebControllers.get(ownerInstanceId);
    if (controllers) {
      this.activeWebControllers.delete(ownerInstanceId);
      await Promise.all(Array.from(controllers, (c) => c.closePort("released")));
    }
  }

  async releaseOwner(ownerInstanceId: string): Promise<void> {
    const desktop = getDesktopSerialBridge();
    if (desktop) {
      if (ownerInstanceId === HOST_PROBE_OWNER_ID && typeof desktop.releaseProbeLeases === "function") {
        await desktop.releaseProbeLeases().catch(() => {});
      } else if (typeof desktop.revokePluginOwner === "function") {
        await desktop.revokePluginOwner(ownerInstanceId).catch(() => {});
      } else if (typeof desktop.releaseOwner === "function") {
        await desktop.releaseOwner(ownerInstanceId).catch(() => {});
      }
    }
    const controllers = this.activeWebControllers.get(ownerInstanceId);
    if (controllers) {
      this.activeWebControllers.delete(ownerInstanceId);
      await Promise.all(Array.from(controllers, (c) => c.closePort("owner_revoked")));
    }
  }

  private trackWebController(ownerInstanceId: string, controller: WebSerialLeaseController): void {
    let set = this.activeWebControllers.get(ownerInstanceId);
    if (!set) {
      set = new Set();
      this.activeWebControllers.set(ownerInstanceId, set);
    }
    set.add(controller);
  }

  private transferWebControllerOwner(
    prevOwner: string,
    nextOwner: string,
    controller: WebSerialLeaseController,
  ): void {
    const prevSet = this.activeWebControllers.get(prevOwner);
    if (prevSet) {
      prevSet.delete(controller);
      if (prevSet.size === 0) {
        this.activeWebControllers.delete(prevOwner);
      }
    }
    this.trackWebController(nextOwner, controller);
  }
}

export const workshopSerialCoordinator = new WorkshopSerialCoordinator();
