"use strict";

const MAX_SERIAL_BYTES = 16384;
const MAX_PENDING_WRITES = 32;
const DEFAULT_OPERATION_MS = 3000;

/**
 * Normalize an incoming serial error code to one of the sanctioned bridge error codes.
 */
function normalizeSerialWorkerError(raw, fallback) {
  const allowed = new Set([
    "serial_binding_missing",
    "serial_worker_failed",
    "serial_worker_exited",
    "serial_operation_timeout",
    "serial_queue_full",
    "serial_data_overflow",
    "serial_port_busy",
    "serial_device_not_functioning",
    "serial_open_failed",
    "serial_write_failed",
    "serial_close_failed",
    "serial_list_failed",
  ]);
  const code = typeof raw === "string" ? raw : raw?.message;
  return allowed.has(code) ? code : fallback;
}

/**
 * Bounded RPC client for a disposable Electron utility process hosting `serialport`.
 * Guarantees late `open` completions are closed immediately if aborted or timed out.
 */
class SerialWorkerClient {
  constructor({
    child,
    operationMs = DEFAULT_OPERATION_MS,
    maxPendingWrites = MAX_PENDING_WRITES,
    onData = () => {},
    onClosed = () => {},
    onError = () => {},
  }) {
    this.child = child;
    this.operationMs = operationMs;
    this.maxPendingWrites = maxPendingWrites;
    this.onData = onData;
    this.onClosed = onClosed;
    this.onError = onError;

    this.nextRequestId = 1;
    this.pending = new Map();
    this.pendingWrites = 0;
    this.stopping = false;
    this.terminated = false;
    this.exited = false;
    this.faulted = false;
    this._exitResolved = false;
    this._exitPromise = new Promise((resolve) => {
      this._resolveExit = () => {
        if (this._exitResolved) return;
        this._exitResolved = true;
        resolve();
      };
    });
    this.readyPromise = new Promise((resolve, reject) => {
      this._resolveReady = resolve;
      this._rejectReady = reject;
    });
    this._readySettled = false;

    this._readyTimer = setTimeout(() => {
      if (!this._readySettled) {
        this._settleReady(false, new Error("serial_operation_timeout"));
        void this.terminate("serial_operation_timeout");
      }
    }, this.operationMs);

    this._onMessage = (message) => this._handleMessage(message);
    this._onExit = () => this._handleExit();

    child.on("message", this._onMessage);
    child.on("exit", this._onExit);
  }

  _settleReady(ok, valueOrError) {
    if (this._readySettled) return;
    this._readySettled = true;
    clearTimeout(this._readyTimer);
    if (ok) this._resolveReady(valueOrError);
    else this._rejectReady(valueOrError);
  }

  _handleMessage(message) {
    if (!message || typeof message !== "object") return;
    if (message.type === "ready") {
      this._settleReady(true, message);
      return;
    }
    if (message.type === "unavailable") {
      const err = new Error(normalizeSerialWorkerError(message.error, "serial_binding_missing"));
      this._settleReady(false, err);
      return;
    }
    if (message.type === "data") {
      if (this.stopping || this.terminated) return;
      const bytes = message.data instanceof Uint8Array
        ? message.data
        : ArrayBuffer.isView(message.data)
          ? new Uint8Array(message.data.buffer, message.data.byteOffset, message.data.byteLength)
          : null;
      if (!bytes) return;
      if (bytes.byteLength > MAX_SERIAL_BYTES) {
        this.onError("serial_data_overflow");
        void this.terminate("serial_data_overflow");
        return;
      }
      this.onData(bytes);
      return;
    }
    if (message.type === "closed") {
      if (!this.stopping) this.onClosed();
      return;
    }
    if (message.type === "error") {
      const code = normalizeSerialWorkerError(message.error, "serial_worker_failed");
      if (!this._readySettled) {
        this._settleReady(false, new Error(code));
      } else if (!this.stopping) {
        this.onError(code);
      }
      return;
    }
    if (Number.isSafeInteger(message.requestId)) {
      const entry = this.pending.get(message.requestId);
      if (!entry) {
        // Late open reply after timeout/abort: force immediate close and termination.
        if (message.ok === true && message.command === "open") {
          this._sendCloseBestEffort();
          void this.terminate("serial_operation_timeout");
        }
        return;
      }
      this.pending.delete(message.requestId);
      clearTimeout(entry.timer);
      if (entry.command === "write") {
        this.pendingWrites = Math.max(0, this.pendingWrites - 1);
      }
      if (message.ok) {
        entry.resolve(message.value);
      } else {
        entry.reject(new Error(normalizeSerialWorkerError(message.error, `serial_${entry.command}_failed`)));
      }
    }
  }

  _handleExit() {
    this.exited = true;
    this.terminated = true;
    this.faulted = false;
    this._resolveExit();
    clearTimeout(this._readyTimer);
    if (!this._readySettled) {
      this._settleReady(false, new Error("serial_worker_exited"));
    }
    const pendingEntries = Array.from(this.pending.values());
    this.pending.clear();
    this.pendingWrites = 0;
    for (const entry of pendingEntries) {
      clearTimeout(entry.timer);
      entry.reject(new Error("serial_worker_exited"));
    }
    if (!this.stopping) {
      this.onClosed();
    }
  }

  _sendCloseBestEffort() {
    if (this.terminated) return;
    try {
      this.child.postMessage({ requestId: this.nextRequestId++, command: "close" });
    } catch {
      // Worker may already be exiting.
    }
  }

  async waitReady() {
    return this.readyPromise;
  }

  async request(command, payload = {}) {
    if (this.terminated) throw new Error("serial_worker_exited");
    if (this.stopping && command !== "close") throw new Error("serial_worker_exited");
    await this.readyPromise;
    if (this.terminated) throw new Error("serial_worker_exited");
    if (command === "write") {
      if (this.pendingWrites >= this.maxPendingWrites) {
        throw new Error("serial_queue_full");
      }
      this.pendingWrites += 1;
    }
    const requestId = this.nextRequestId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        if (!this.pending.has(requestId)) return;
        this.pending.delete(requestId);
        if (command === "write") {
          this.pendingWrites = Math.max(0, this.pendingWrites - 1);
        }
        if (command === "open") {
          // Ensure any late-completing open is immediately closed.
          this._sendCloseBestEffort();
        }
        reject(new Error("serial_operation_timeout"));
      }, this.operationMs);
      this.pending.set(requestId, { command, resolve, reject, timer });
      try {
        this.child.postMessage({ requestId, command, ...payload });
      } catch {
        this.pending.delete(requestId);
        clearTimeout(timer);
        if (command === "write") {
          this.pendingWrites = Math.max(0, this.pendingWrites - 1);
        }
        reject(new Error("serial_worker_exited"));
      }
    });
  }

  async terminate(reason) {
    if (this.exited) {
      return { exited: true, faulted: false };
    }
    this.stopping = true;
    clearTimeout(this._readyTimer);
    if (!this._readySettled) {
      this._settleReady(false, new Error(reason || "serial_worker_exited"));
    }
    const pendingEntries = Array.from(this.pending.values());
    this.pending.clear();
    this.pendingWrites = 0;
    for (const entry of pendingEntries) {
      clearTimeout(entry.timer);
      entry.reject(new Error(reason || "serial_worker_exited"));
    }
    if (!this.exited) {
      try {
        this.child.kill();
      } catch {
        // Ignore already-dead process.
      }
      // Wait for actual child process `exit` event. NEVER fabricate `terminated = true`
      // on timeout; report `faulted: true` so the bridge holds the endpoint lock until
      // the OS process actually exits.
      let fallbackTimer = null;
      let timedOut = false;
      await Promise.race([
        this._exitPromise,
        new Promise((resolve) => {
          fallbackTimer = setTimeout(() => {
            timedOut = true;
            this.faulted = true;
            resolve();
          }, this.operationMs);
        }),
      ]);
      if (fallbackTimer) clearTimeout(fallbackTimer);
      if (timedOut && !this.exited) {
        return { exited: false, faulted: true, exitPromise: this._exitPromise };
      }
    }
    return { exited: true, faulted: false };
  }
}

module.exports = {
  MAX_SERIAL_BYTES,
  MAX_PENDING_WRITES,
  DEFAULT_OPERATION_MS,
  normalizeSerialWorkerError,
  SerialWorkerClient,
};
