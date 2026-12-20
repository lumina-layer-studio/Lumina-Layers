import type { SerialErrorCode, SerialLeaseEvent, SerialLeaseHandle } from "./types";
import { HELLO_BAUD_RATE, MAX_HANDOFF_BUFFER_BYTES } from "./helloProtocol";

const CLOSE_WRITE_DRAIN_MS = 200;

interface WebSerialPortLike {
  open(options: {
    baudRate: number;
    dataBits?: 7 | 8;
    stopBits?: 1 | 2;
    parity?: "none" | "even" | "odd";
    flowControl?: "none" | "hardware";
  }): Promise<void>;
  close(): Promise<void>;
  getInfo?: () => { usbVendorId?: number; usbProductId?: number };
  readable: ReadableStream<Uint8Array> | null;
  writable: WritableStream<Uint8Array> | null;
}

interface NavigatorSerialLike {
  requestPort(options?: { filters?: Array<{ usbVendorId?: number; usbProductId?: number }> }): Promise<WebSerialPortLike>;
  getPorts(): Promise<WebSerialPortLike[]>;
}

export function isWebSerialSupported(): boolean {
  if (typeof window === "undefined" || typeof navigator === "undefined") return false;
  if (!window.isSecureContext) return false;
  const serial = (navigator as Navigator & { serial?: NavigatorSerialLike }).serial;
  return Boolean(serial && typeof serial.requestPort === "function");
}

export function classifyWebSerialError(error: unknown): SerialErrorCode {
  if (error instanceof DOMException) {
    if (error.name === "NotFoundError") return "user_cancelled";
    if (error.name === "SecurityError") return "policy_disabled";
    if (error.name === "NotAllowedError") return "permission_revoked";
    if (error.name === "InvalidStateError" || error.name === "NetworkError") return "serial_port_busy";
  }
  const msg = error instanceof Error ? error.message : String(error ?? "");
  if (/policy|permissions policy/i.test(msg)) return "policy_disabled";
  if (/revoked|not allowed/i.test(msg)) return "permission_revoked";
  if (/busy|already open|in use/i.test(msg)) return "serial_port_busy";
  if (/cancel|no port selected/i.test(msg)) return "user_cancelled";
  return "serial_open_failed";
}

function formatWebSerialLabel(port: WebSerialPortLike): string {
  const info = port.getInfo?.();
  if (info?.usbVendorId !== undefined && info?.usbProductId !== undefined) {
    const vid = info.usbVendorId.toString(16).padStart(4, "0");
    const pid = info.usbProductId.toString(16).padStart(4, "0");
    return `USB Serial ${vid}:${pid}`;
  }
  return "Web Serial Device";
}

export interface ManagedWebSerialLease extends SerialLeaseHandle {
  handoffTo(nextOwnerInstanceId: string, trailingBytes?: Uint8Array): ManagedWebSerialLease;
}

/**
 * Manages one exclusively opened Web Serial port with:
 * - A single bounded receive queue that preserves bytes arriving while no listener is attached
 *   (e.g., during handoff confirmation), delivering them in FIFO order on new owner subscribe;
 * - Abortable writer teardown so a stalled write NEVER hangs past the probe timeout;
 * - Clean `cancel reader -> abort writer -> unlock -> close` teardown;
 * - Atomic ownership handoff with owner-change notification.
 */
export class WebSerialLeaseController {
  private readonly port: WebSerialPortLike;
  private readonly displayLabel: string;
  private readonly onOwnerChanged?: (prevOwner: string, nextOwner: string, controller: WebSerialLeaseController) => void;
  private ownerInstanceId: string;
  private generation: number;
  private leaseId: string;
  private open = false;
  private closing = false;
  private closePromise?: Promise<void>;
  private reader: ReadableStreamDefaultReader<Uint8Array> | null = null;
  private activeWriter: WritableStreamDefaultWriter<Uint8Array> | null = null;
  private readLoopPromise: Promise<void> | null = null;
  private writeQueue: Promise<void> = Promise.resolve();
  private listeners = new Set<(event: SerialLeaseEvent) => void>();
  private receiveQueue: Uint8Array[] = [];
  private receiveQueueBytes = 0;

  constructor(
    port: WebSerialPortLike,
    ownerInstanceId: string,
    generation: number,
    options: {
      onOwnerChanged?: (prevOwner: string, nextOwner: string, controller: WebSerialLeaseController) => void;
    } = {},
  ) {
    this.port = port;
    this.displayLabel = formatWebSerialLabel(port);
    this.ownerInstanceId = ownerInstanceId;
    this.generation = generation;
    this.onOwnerChanged = options.onOwnerChanged;
    this.leaseId = `web-${generation}-${Math.random().toString(36).slice(2, 10)}`;
  }

  getOwnerInstanceId(): string {
    return this.ownerInstanceId;
  }

  async openPort(baudRate: number = HELLO_BAUD_RATE): Promise<void> {
    if (this.open) return;
    await this.port.open({
      baudRate,
      dataBits: 8,
      stopBits: 1,
      parity: "none",
      flowControl: "none",
    });
    this.open = true;
    this.startReadLoop();
  }

  private enqueueReceiveChunk(chunk: Uint8Array, prepend = false): boolean {
    if (chunk.byteLength === 0) return true;
    if (this.receiveQueueBytes + chunk.byteLength > MAX_HANDOFF_BUFFER_BYTES) {
      this.emit({ type: "error", error: "serial_data_overflow" });
      void this.closePort("serial_data_overflow").catch(() => {});
      return false;
    }
    const copy = new Uint8Array(chunk);
    if (prepend) {
      this.receiveQueue.unshift(copy);
    } else {
      this.receiveQueue.push(copy);
    }
    this.receiveQueueBytes += copy.byteLength;
    return true;
  }

  private startReadLoop(): void {
    const readable = this.port.readable;
    if (!readable) return;
    const reader = readable.getReader();
    this.reader = reader;
    this.readLoopPromise = (async () => {
      try {
        while (this.open && !this.closing) {
          const { value, done } = await reader.read();
          if (done) break;
          if (value && value.byteLength > 0) {
            const bytes = new Uint8Array(value);
            if (this.listeners.size === 0 || this.receiveQueue.length > 0) {
              // Preserve arriving bytes in bounded FIFO queue until any queued prefix drains.
              this.enqueueReceiveChunk(bytes, false);
            } else {
              this.emit({ type: "data", data: bytes });
            }
          }
        }
      } catch (err) {
        if (!this.closing) {
          this.emit({ type: "error", error: classifyWebSerialError(err) });
        }
      } finally {
        try {
          reader.releaseLock();
        } catch {
          // Already unlocked.
        }
        if (this.reader === reader) {
          this.reader = null;
        }
        if (!this.closing && this.open) {
          this.open = false;
          this.emit({ type: "closed", reason: "port_closed" });
        }
      }
    })();
  }

  private emit(event: SerialLeaseEvent): void {
    for (const listener of Array.from(this.listeners)) {
      try {
        listener(event);
      } catch {
        // Isolate subscriber exceptions.
      }
    }
  }

  createHandle(): ManagedWebSerialLease {
    const boundLeaseId = this.leaseId;
    const boundOwner = this.ownerInstanceId;
    const boundGeneration = this.generation;

    const assertCurrent = () => {
      if (this.leaseId !== boundLeaseId || !this.open || this.closing) {
        throw new Error("invalid_lease");
      }
    };

    const handle: ManagedWebSerialLease = {
      leaseId: boundLeaseId,
      ownerInstanceId: boundOwner,
      generation: boundGeneration,
      displayLabel: this.displayLabel,
      transport: "web-serial",
      get isOpen() {
        return handle.leaseId === boundLeaseId && !thisClosing() && isStillOpen();
      },
      write: async (bytes: Uint8Array, signal?: AbortSignal) => {
        assertCurrent();
        if (signal?.aborted) {
          throw new Error("serial_operation_timeout");
        }
        const copy = new Uint8Array(bytes);
        const writeTask = this.writeQueue.catch(() => {}).then(async () => {
          assertCurrent();
          if (signal?.aborted) {
            throw new Error("serial_operation_timeout");
          }
          const writable = this.port.writable;
          if (!writable) throw new Error("serial_write_failed");
          const writer = writable.getWriter();
          this.activeWriter = writer;

          let abortListener: (() => void) | null = null;
          try {
            if (signal) {
              await new Promise<void>((resolve, reject) => {
                abortListener = () => {
                  void writer.abort("serial_operation_timeout").catch(() => {});
                  reject(new Error("serial_operation_timeout"));
                };
                signal.addEventListener("abort", abortListener, { once: true });
                writer.write(copy).then(
                  () => resolve(),
                  (err) => reject(err),
                );
              });
            } else {
              await writer.write(copy);
            }
          } finally {
            if (signal && abortListener) {
              signal.removeEventListener("abort", abortListener);
            }
            if (this.activeWriter === writer) {
              this.activeWriter = null;
            }
            try {
              writer.releaseLock();
            } catch {
              // Writer may already be released/aborted.
            }
          }
        });
        this.writeQueue = writeTask.catch(() => {});
        return writeTask;
      },
      subscribe: (listener) => {
        assertCurrent();
        this.listeners.add(listener);
        if (this.receiveQueue.length > 0) {
          queueMicrotask(() => {
            if (this.leaseId !== boundLeaseId || !this.open || this.closing || this.listeners.size === 0) return;
            this.receiveQueueBytes = 0;
            for (const bytes of this.receiveQueue.splice(0)) {
              this.emit({ type: "data", data: bytes });
            }
          });
        }
        return () => {
          this.listeners.delete(listener);
        };
      },
      close: () => this.leaseId === boundLeaseId ? this.closePort("closed_by_owner") : Promise.resolve(),
      handoffTo: (nextOwnerInstanceId: string, trailingBytes?: Uint8Array) => {
        assertCurrent();
        if (trailingBytes && trailingBytes.byteLength > 0) {
          if (this.receiveQueueBytes + trailingBytes.byteLength > MAX_HANDOFF_BUFFER_BYTES) {
            this.emit({ type: "error", error: "serial_data_overflow" });
            void this.closePort("serial_data_overflow").catch(() => {});
            throw new Error("serial_data_overflow");
          }
        }
        const prevOwner = this.ownerInstanceId;
        this.listeners.clear();
        this.ownerInstanceId = nextOwnerInstanceId;
        this.generation += 1;
        this.leaseId = `web-${this.generation}-${Math.random().toString(36).slice(2, 10)}`;
        if (trailingBytes && trailingBytes.byteLength > 0) {
          // Prepend ACK trailingBytes BEFORE any subsequent bytes that arrived during confirmation.
          this.enqueueReceiveChunk(trailingBytes, true);
        }
        this.onOwnerChanged?.(prevOwner, nextOwnerInstanceId, this);
        return this.createHandle();
      },
    };

    const thisClosing = () => this.closing;
    const isStillOpen = () => this.open && this.leaseId === boundLeaseId;
    return handle;
  }

  closePort(reason = "closed"): Promise<void> {
    return this.closePromise ??= this.finishClose(reason);
  }

  private async finishClose(reason: string): Promise<void> {
    this.closing = true;
    this.open = false;
    this.receiveQueue = [];
    this.receiveQueueBytes = 0;

    if (this.reader) {
      try {
        await this.reader.cancel();
      } catch {
        // Ignore cancel failure during disconnect.
      }
    }
    if (this.activeWriter) {
      const writer = this.activeWriter;
      this.activeWriter = null;
      try {
        await writer.abort(reason);
      } catch {
        // Ignore abort error on stalled stream.
      }
      try {
        writer.releaseLock();
      } catch {
        // Already unlocked.
      }
    }
    if (this.readLoopPromise) {
      try {
        await Promise.race([
          this.readLoopPromise,
          new Promise<void>((resolve) => setTimeout(resolve, CLOSE_WRITE_DRAIN_MS)),
        ]);
      } catch {
        // Already handled inside readLoop.
      }
      this.readLoopPromise = null;
    }
    try {
      await Promise.race([
        this.writeQueue,
        new Promise<void>((resolve) => setTimeout(resolve, CLOSE_WRITE_DRAIN_MS)),
      ]);
    } catch {
      // Ignore pending write failure on close.
    }
    try {
      await this.port.close();
      this.emit({ type: "closed", reason });
    } finally {
      this.listeners.clear();
    }
  }
}

/**
 * Request a Web Serial port directly inside a user gesture handler.
 * NEVER await catalog downloads or network requests before calling this!
 */
export async function requestWebSerialPortDirect(): Promise<
  { ok: true; port: WebSerialPortLike } | { ok: false; error: SerialErrorCode }
> {
  if (!isWebSerialSupported()) {
    return { ok: false, error: "browser_unsupported" };
  }
  const serial = (navigator as Navigator & { serial: NavigatorSerialLike }).serial;
  try {
    const port = await serial.requestPort();
    return { ok: true, port };
  } catch (err) {
    return { ok: false, error: classifyWebSerialError(err) };
  }
}
