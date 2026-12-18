import {
  HELLO_BAUD_RATE,
  HELLO_TIMEOUT_MS,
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

function getDesktopSerialBridge(): DesktopSerialIpcBridge | null {
  if (typeof window === "undefined") return null;
  const api = (window as unknown as { electronAPI?: { serial?: DesktopSerialIpcBridge } }).electronAPI;
  return api?.serial ?? null;
}

class DesktopSerialLeaseHandle implements SerialLeaseHandle {
  public readonly transport: SerialTransportKind = "desktop-native";
  private readonly bridge: DesktopSerialIpcBridge;
  private readonly listeners = new Set<(event: SerialLeaseEvent) => void>();
  private unsubscribeIpc: (() => void) | null = null;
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
  ) {
    this.bridge = bridge;
    this._leaseId = leaseId;
    this._ownerInstanceId = ownerInstanceId;
    this._generation = generation;
    this._displayLabel = displayLabel;

    this.unsubscribeIpc = bridge.onEvent((payload) => {
      if (payload.leaseHandle !== this._leaseId) return;
      if (payload.type === "data" && payload.data) {
        const bytes = payload.data instanceof Uint8Array
          ? payload.data
          : new Uint8Array(payload.data);
        this.emit({ type: "data", data: bytes });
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

  async write(bytes: Uint8Array): Promise<void> {
    if (!this.open) throw new Error("invalid_lease");
    const res = await this.bridge.write(this._leaseId, bytes);
    if (res.status !== "ok") {
      throw new Error(res.error || "serial_write_failed");
    }
  }

  subscribe(listener: (event: SerialLeaseEvent) => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  async close(): Promise<void> {
    if (!this.open) return;
    this.open = false;
    this.cleanupIpc();
    try {
      await this.bridge.close(this._leaseId);
    } finally {
      this.listeners.clear();
    }
  }

  async handoffTo(nextOwnerInstanceId: string, trailingBytes?: Uint8Array): Promise<SerialLeaseHandle> {
    if (!this.open) throw new Error("lease_not_open");
    const res = await this.bridge.handoff(this._leaseId, {
      nextOwnerInstanceId,
      trailingBytes: trailingBytes && trailingBytes.byteLength > 0 ? trailingBytes : undefined,
    });
    if (res.status !== "ok" || !res.leaseHandle) {
      throw new Error(res.error || "invalid_lease");
    }
    // Old handle is now invalid immediately.
    this.open = false;
    this.cleanupIpc();
    this.listeners.clear();
    return new DesktopSerialLeaseHandle(
      this.bridge,
      res.leaseHandle,
      res.ownerInstanceId || nextOwnerInstanceId,
      res.generation ?? this._generation + 1,
      res.displayLabel || this._displayLabel,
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
      const req = await desktop.requestLease(ownerInstanceId);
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
    const controller = new WebSerialLeaseController(requested.port, ownerInstanceId, this.webGeneration);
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
   * Zero background scanning, zero retries, bounded 1 KiB/frame, 8 KiB total, 3s timeout.
   */
  async identifyHardwareOnDemand(options: {
    probeOwnerId?: string;
    signal?: AbortSignal;
    timeoutMs?: number;
    handoffHoldMs?: number;
  } = {}): Promise<HelloProbeOutcome> {
    const probeOwnerId = options.probeOwnerId ?? `probe:${Date.now()}`;
    const timeoutMs = options.timeoutMs ?? HELLO_TIMEOUT_MS;
    const handoffHoldMs = options.handoffHoldMs ?? DEFAULT_HANDOFF_HOLD_MS;

    const conn = await this.connectDirect(probeOwnerId, { baudRate: HELLO_BAUD_RATE });
    if (conn.status === "cancelled") return { status: "cancelled" };
    if (conn.status === "error") return { status: "error", error: conn.error };

    const lease = conn.lease;
    const challenge = createHelloChallenge();
    const decoder = new HelloStreamDecoder(challenge);
    const frameBytes = encodeHelloRequest(challenge);

    return new Promise<HelloProbeOutcome>((resolve) => {
      let settled = false;
      let timer: ReturnType<typeof setTimeout> | null = null;
      let unsub: (() => void) | null = null;

      const finishAndClose = (outcome: HelloProbeOutcome) => {
        if (settled) return;
        settled = true;
        if (timer) clearTimeout(timer);
        unsub?.();
        options.signal?.removeEventListener("abort", onAbort);
        void lease.close().finally(() => resolve(outcome));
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
          finishAndClose({ status: "unidentified", reason: "no_response" });
          return;
        }
        if (ev.type === "error") {
          finishAndClose({ status: "error", error: (ev.error as SerialErrorCode) || "serial_open_failed" });
          return;
        }
        if (ev.type === "data") {
          const step = decoder.feed(ev.data);
          if (step.status === "error") {
            finishAndClose({ status: "unidentified", reason: step.reason });
            return;
          }
          if (step.status === "identified") {
            settled = true;
            if (timer) clearTimeout(timer);
            unsub?.();
            options.signal?.removeEventListener("abort", onAbort);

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
              identity: step.identity,
              displayLabel: lease.displayLabel,
              handoffTo: async (nextOwnerInstanceId: string) => {
                if (handedOff || released) {
                  throw new Error("invalid_lease");
                }
                handedOff = true;
                clearTimeout(holdTimer);
                if (lease instanceof DesktopSerialLeaseHandle) {
                  return lease.handoffTo(nextOwnerInstanceId, step.trailingBytes);
                }
                // Web Serial lease controller handoff
                const webLease = lease as unknown as {
                  handoffTo?: (nextOwner: string, trailing?: Uint8Array) => SerialLeaseHandle;
                };
                if (typeof webLease.handoffTo === "function") {
                  return webLease.handoffTo(nextOwnerInstanceId, step.trailingBytes);
                }
                throw new Error("invalid_lease");
              },
              release: async () => {
                if (released || handedOff) return;
                released = true;
                clearTimeout(holdTimer);
                await lease.close();
              },
            });
          }
        }
      });

      timer = setTimeout(() => {
        finishAndClose({ status: "unidentified", reason: "no_response" });
      }, timeoutMs);

      // Send ONE single UTF-8 JSONL hello frame, no retries.
      void lease.write(frameBytes).catch((err) => {
        const code = err instanceof Error ? (err.message as SerialErrorCode) : "serial_write_failed";
        finishAndClose({ status: "error", error: code });
      });
    });
  }

  async releaseOwner(ownerInstanceId: string): Promise<void> {
    const desktop = getDesktopSerialBridge();
    if (desktop) {
      await desktop.releaseOwner(ownerInstanceId).catch(() => {});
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
}

export const workshopSerialCoordinator = new WorkshopSerialCoordinator();
