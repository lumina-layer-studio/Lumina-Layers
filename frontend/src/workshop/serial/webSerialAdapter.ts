import type { SerialErrorCode, SerialLeaseEvent, SerialLeaseHandle } from "./types";
import { HELLO_BAUD_RATE } from "./helloProtocol";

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
 * Manages one exclusively opened Web Serial port with a single reader loop,
 * clean `cancel reader -> unlock -> close` teardown, and atomic ownership handoff.
 */
export class WebSerialLeaseController {
  private readonly port: WebSerialPortLike;
  private readonly displayLabel: string;
  private ownerInstanceId: string;
  private generation: number;
  private leaseId: string;
  private open = false;
  private closing = false;
  private reader: ReadableStreamDefaultReader<Uint8Array> | null = null;
  private readLoopPromise: Promise<void> | null = null;
  private writeQueue: Promise<void> = Promise.resolve();
  private listeners = new Set<(event: SerialLeaseEvent) => void>();
  private pendingTrailing: Uint8Array[] = [];

  constructor(port: WebSerialPortLike, ownerInstanceId: string, generation: number) {
    this.port = port;
    this.displayLabel = formatWebSerialLabel(port);
    this.ownerInstanceId = ownerInstanceId;
    this.generation = generation;
    this.leaseId = `web-${generation}-${Math.random().toString(36).slice(2, 10)}`;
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
            this.emit({ type: "data", data: new Uint8Array(value) });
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
      write: async (bytes: Uint8Array) => {
        assertCurrent();
        const copy = new Uint8Array(bytes);
        this.writeQueue = this.writeQueue.then(async () => {
          assertCurrent();
          const writable = this.port.writable;
          if (!writable) throw new Error("serial_write_failed");
          const writer = writable.getWriter();
          try {
            await writer.write(copy);
          } finally {
            writer.releaseLock();
          }
        });
        return this.writeQueue;
      },
      subscribe: (listener) => {
        assertCurrent();
        this.listeners.add(listener);
        if (this.pendingTrailing.length > 0) {
          const queued = this.pendingTrailing.splice(0);
          queueMicrotask(() => {
            if (this.leaseId !== boundLeaseId || !this.open) return;
            for (const bytes of queued) {
              this.emit({ type: "data", data: bytes });
            }
          });
        }
        return () => {
          this.listeners.delete(listener);
        };
      },
      close: async () => {
        if (this.leaseId !== boundLeaseId) return;
        await this.closePort("closed_by_owner");
      },
      handoffTo: (nextOwnerInstanceId: string, trailingBytes?: Uint8Array) => {
        assertCurrent();
        // Atomic ownership transfer: clear previous owner listeners, advance generation & leaseId.
        this.listeners.clear();
        this.ownerInstanceId = nextOwnerInstanceId;
        this.generation += 1;
        this.leaseId = `web-${this.generation}-${Math.random().toString(36).slice(2, 10)}`;
        const nextHandle = this.createHandle();
        if (trailingBytes && trailingBytes.byteLength > 0) {
          this.pendingTrailing.push(new Uint8Array(trailingBytes));
        }
        return nextHandle;
      },
    };

    const thisClosing = () => this.closing;
    const isStillOpen = () => this.open && this.leaseId === boundLeaseId;
    return handle;
  }

  async closePort(reason = "closed"): Promise<void> {
    if (this.closing) return;
    this.closing = true;
    this.open = false;

    if (this.reader) {
      try {
        await this.reader.cancel();
      } catch {
        // Ignore cancel failure during disconnect.
      }
    }
    if (this.readLoopPromise) {
      try {
        await this.readLoopPromise;
      } catch {
        // Already handled inside readLoop.
      }
      this.readLoopPromise = null;
    }
    try {
      await this.writeQueue;
    } catch {
      // Ignore pending write failure on close.
    }
    try {
      await this.port.close();
    } catch {
      // Port may already be physically unplugged.
    }
    this.emit({ type: "closed", reason });
    this.listeners.clear();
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
