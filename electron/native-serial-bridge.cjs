"use strict";

const { randomBytes } = require("node:crypto");
const {
  SerialWorkerClient,
  MAX_SERIAL_BYTES,
  DEFAULT_OPERATION_MS,
  normalizeSerialWorkerError,
} = require("./serial-worker-client.cjs");

const SERIAL_EVENT_CHANNEL = "workshop-serial-event";
const MAX_HANDOFF_BUFFER_BYTES = 8192;
const OWNER_ID_PATTERN = /^[a-zA-Z0-9._:@/#-]{1,128}$/;

function createOpaqueHandle() {
  return randomBytes(24).toString("base64url");
}

function normalizeEndpointKey(rawPath, platform = process.platform) {
  if (typeof rawPath !== "string") return "";
  const trimmed = rawPath.trim();
  if (!trimmed) return "";
  if (platform === "win32") {
    return trimmed.replace(/^\\\\\.\\/, "").toLowerCase();
  }
  if (platform === "darwin") {
    // Normalize /dev/tty.* and /dev/cu.* aliases to the same physical endpoint key.
    return trimmed.replace(/^\/dev\/(?:tty|cu)\./, "/dev/serial-alias.");
  }
  return trimmed;
}

function formatSafePortLabel(portInfo) {
  const parts = [];
  if (portInfo.friendlyName) parts.push(portInfo.friendlyName);
  else if (portInfo.manufacturer) parts.push(portInfo.manufacturer);
  if (portInfo.vendorId && portInfo.productId) {
    parts.push(`USB ${portInfo.vendorId}:${portInfo.productId}`);
  }
  const label = parts.join(" · ").trim();
  return label ? label.slice(0, 128) : "Serial Device";
}

function isValidOwnerInstanceId(value) {
  return typeof value === "string" && OWNER_ID_PATTERN.test(value);
}

/**
 * Neutral main-process exclusive serial lease bridge.
 *
 * Security & ownership invariants:
 * - Zero fixed VID/PID filtering, zero automatic reopen by path, zero private boot parsing.
 * - Leases are bound to (endpointKey, webContents, senderFrame, frameUrl, ownerInstanceId, generation).
 * - Every IPC call validates trusted sender + exact frame + unguessable opaque lease handle.
 * - Supports atomic fast-handoff from probe owner to confirmed plugin owner without closing/reopening.
 * - Missing native `serialport` binding degrades gracefully without breaking non-serial features.
 */
function createNativeSerialBridge({
  isTrustedIpcSender,
  pickPort,
  spawnWorker,
  operationMs = DEFAULT_OPERATION_MS,
  platform = process.platform,
}) {
  /** @type {Map<string, any>} leaseHandle -> leaseRecord */
  const leasesByHandle = new Map();
  /** @type {Map<string, any>} endpointKey -> leaseRecord */
  const leasesByEndpoint = new Map();
  /** @type {Map<number, { webContents: any, detach: () => void }>} */
  const watchedSenders = new Map();

  let selectionInFlight = null;
  let generationCounter = 0;
  let availability = { status: "uninitialized", error: null };

  function emitLeaseEvent(lease, eventPayload) {
    if (!lease || lease.released) return;
    if (lease.webContents?.isDestroyed?.()) return;
    try {
      lease.webContents.send(SERIAL_EVENT_CHANNEL, {
        leaseHandle: lease.handle,
        ownerInstanceId: lease.ownerInstanceId,
        generation: lease.generation,
        ...eventPayload,
      });
    } catch {
      // Renderer may be gone; cleanup handlers reclaim the lease.
    }
  }

  function watchSender(webContents) {
    if (!webContents || typeof webContents.id !== "number") return;
    if (watchedSenders.has(webContents.id)) return;
    const reclaimAllForSender = () => {
      void releaseByWebContentsId(webContents.id, "renderer_lifecycle");
    };
    webContents.on("did-navigate", reclaimAllForSender);
    webContents.on("render-process-gone", reclaimAllForSender);
    webContents.on("destroyed", reclaimAllForSender);
    const detach = () => {
      webContents.removeListener?.("did-navigate", reclaimAllForSender);
      webContents.removeListener?.("render-process-gone", reclaimAllForSender);
      webContents.removeListener?.("destroyed", reclaimAllForSender);
      watchedSenders.delete(webContents.id);
    };
    watchedSenders.set(webContents.id, { webContents, detach });
  }

  function validateLeaseAccess(event, leaseHandle) {
    if (!isTrustedIpcSender(event)) {
      return { lease: null, error: "untrusted_sender" };
    }
    if (typeof leaseHandle !== "string" || !leaseHandle) {
      return { lease: null, error: "invalid_lease" };
    }
    const lease = leasesByHandle.get(leaseHandle);
    if (!lease || lease.released) {
      return { lease: null, error: "invalid_lease" };
    }
    if (
      lease.webContents !== event.sender
      || lease.senderFrame !== event.senderFrame
      || lease.frameUrl !== event.senderFrame?.url
    ) {
      return { lease: null, error: "lease_owner_mismatch" };
    }
    return { lease, error: null };
  }

  function createWorkerClient(callbacks = {}) {
    const child = spawnWorker();
    return new SerialWorkerClient({
      child,
      operationMs,
      ...callbacks,
    });
  }

  async function probeAvailabilityAndList() {
    let client;
    try {
      client = createWorkerClient();
      await client.waitReady();
      const ports = await client.request("list");
      availability = { status: "ready", error: null };
      await client.terminate();
      return { ok: true, ports: Array.isArray(ports) ? ports : [] };
    } catch (error) {
      const code = normalizeSerialWorkerError(error, "serial_list_failed");
      if (code === "serial_binding_missing") {
        availability = { status: "unavailable", error: "serial_binding_missing" };
      }
      await client?.terminate(code);
      return { ok: false, error: code };
    }
  }

  async function getStatus(event) {
    if (!isTrustedIpcSender(event)) {
      return { status: "error", error: "untrusted_sender" };
    }
    if (availability.status === "uninitialized") {
      const check = await probeAvailabilityAndList();
      if (!check.ok && check.error === "serial_binding_missing") {
        return {
          status: "unavailable",
          error: "serial_binding_missing",
          activeLeaseCount: leasesByHandle.size,
        };
      }
      if (!check.ok) {
        return {
          status: "degraded",
          error: check.error,
          activeLeaseCount: leasesByHandle.size,
        };
      }
    }
    return {
      status: availability.status,
      error: availability.error,
      activeLeaseCount: leasesByHandle.size,
    };
  }

  async function requestLease(event, { ownerInstanceId } = {}) {
    if (!isTrustedIpcSender(event)) {
      return { status: "error", error: "untrusted_sender" };
    }
    if (!isValidOwnerInstanceId(ownerInstanceId)) {
      return { status: "error", error: "invalid_owner" };
    }
    if (selectionInFlight) {
      return { status: "error", error: "selection_in_progress" };
    }

    const controller = new AbortController();
    selectionInFlight = controller;
    const frame = event.senderFrame;
    const frameUrl = frame?.url;
    watchSender(event.sender);

    try {
      const listed = await probeAvailabilityAndList();
      if (!listed.ok) {
        return { status: "error", error: listed.error };
      }
      if (
        controller.signal.aborted
        || !isTrustedIpcSender(event)
        || event.senderFrame !== frame
        || frame?.url !== frameUrl
      ) {
        return { status: "cancelled" };
      }

      const pickerItems = listed.ports.map((item) => {
        const endpointKey = normalizeEndpointKey(item.path, platform);
        const existingLease = leasesByEndpoint.get(endpointKey);
        return {
          path: item.path,
          displayLabel: formatSafePortLabel(item),
          manufacturer: item.manufacturer,
          friendlyName: item.friendlyName,
          vendorId: item.vendorId,
          productId: item.productId,
          busy: Boolean(existingLease && !existingLease.released),
          busyOwnerInstanceId: existingLease?.ownerInstanceId ?? null,
        };
      });

      const selectedPath = await pickPort(event, pickerItems, controller.signal);
      if (
        !selectedPath
        || controller.signal.aborted
        || !isTrustedIpcSender(event)
        || event.senderFrame !== frame
        || frame?.url !== frameUrl
      ) {
        return { status: "cancelled" };
      }

      const chosen = listed.ports.find((item) => item.path === selectedPath);
      if (!chosen) {
        return { status: "error", error: "invalid_port_selection" };
      }

      const endpointKey = normalizeEndpointKey(chosen.path, platform);
      const existing = leasesByEndpoint.get(endpointKey);
      if (existing && !existing.released) {
        // Never overwrite an active or selected-but-unopened lease on the same endpoint.
        return {
          status: "busy",
          error: "serial_port_busy",
          ownerInstanceId: existing.ownerInstanceId,
        };
      }

      generationCounter += 1;
      const handle = createOpaqueHandle();
      const lease = {
        handle,
        endpointKey,
        path: chosen.path,
        displayLabel: formatSafePortLabel(chosen),
        webContents: event.sender,
        webContentsId: event.sender?.id ?? -1,
        senderFrame: frame,
        frameUrl,
        ownerInstanceId,
        generation: generationCounter,
        worker: null,
        openState: "idle", // "idle" | "opening" | "open" | "closing"
        released: false,
      };
      leasesByHandle.set(handle, lease);
      leasesByEndpoint.set(endpointKey, lease);

      return {
        status: "leased",
        leaseHandle: handle,
        ownerInstanceId,
        generation: lease.generation,
        displayLabel: lease.displayLabel,
      };
    } catch (error) {
      return {
        status: "error",
        error: normalizeSerialWorkerError(error, "serial_list_failed"),
      };
    } finally {
      if (selectionInFlight === controller) {
        selectionInFlight = null;
      }
    }
  }

  async function releaseLeaseRecord(lease, reason = "closed", { notify = false } = {}) {
    if (!lease || lease.released) return;
    lease.released = true;
    leasesByHandle.delete(lease.handle);
    if (leasesByEndpoint.get(lease.endpointKey) === lease) {
      leasesByEndpoint.delete(lease.endpointKey);
    }

    const worker = lease.worker;
    lease.worker = null;
    lease.openState = "closing";

    if (worker) {
      try {
        if (!worker.stopping && !worker.terminated) {
          await worker.request("close");
        }
      } catch {
        // Worker termination guarantees port release even if close times out.
      } finally {
        await worker.terminate(reason);
      }
    }

    if (notify) {
      emitLeaseEvent(lease, { type: "closed", reason });
    }
  }

  async function openLease(event, leaseHandle, options = {}) {
    const { lease, error } = validateLeaseAccess(event, leaseHandle);
    if (error) return { status: "error", error };
    if (lease.openState === "open" || lease.openState === "opening") {
      return { status: "error", error: "lease_already_open" };
    }

    lease.openState = "opening";
    const baudRate = Number.isInteger(options?.baudRate) && options.baudRate > 0 ? options.baudRate : 115200;

    let worker;
    try {
      worker = createWorkerClient({
        onData: (bytes) => {
          emitLeaseEvent(lease, { type: "data", data: bytes });
        },
        onClosed: () => {
          if (!lease.released) {
            const staleHandle = lease.handle;
            const staleOwner = lease.ownerInstanceId;
            const staleGen = lease.generation;
            void releaseLeaseRecord(lease, "port_closed").then(() => {
              if (!lease.webContents?.isDestroyed?.()) {
                try {
                  lease.webContents.send(SERIAL_EVENT_CHANNEL, {
                    leaseHandle: staleHandle,
                    ownerInstanceId: staleOwner,
                    generation: staleGen,
                    type: "closed",
                    reason: "port_closed",
                  });
                } catch {
                  // Ignore if renderer vanished.
                }
              }
            });
          }
        },
        onError: (code) => {
          if (!lease.released) {
            const staleHandle = lease.handle;
            const staleOwner = lease.ownerInstanceId;
            const staleGen = lease.generation;
            void releaseLeaseRecord(lease, code).then(() => {
              if (!lease.webContents?.isDestroyed?.()) {
                try {
                  lease.webContents.send(SERIAL_EVENT_CHANNEL, {
                    leaseHandle: staleHandle,
                    ownerInstanceId: staleOwner,
                    generation: staleGen,
                    type: "error",
                    error: code,
                  });
                } catch {
                  // Ignore if renderer vanished.
                }
              }
            });
          }
        },
      });
      lease.worker = worker;
      await worker.request("open", { path: lease.path, baudRate });
      if (lease.released) {
        // Late open completed after the lease was cancelled/released -> immediately close.
        try {
          await worker.request("close");
        } catch {
          // Best effort before terminate.
        }
        await worker.terminate("late_open_closed");
        return { status: "error", error: "lease_released" };
      }
      lease.openState = "open";
      return { status: "ok", generation: lease.generation };
    } catch (failure) {
      const code = normalizeSerialWorkerError(failure, "serial_open_failed");
      await releaseLeaseRecord(lease, code);
      return { status: "error", error: code };
    }
  }

  async function writeLease(event, leaseHandle, bytes) {
    const { lease, error } = validateLeaseAccess(event, leaseHandle);
    if (error) return { status: "error", error };
    if (lease.openState !== "open" || !lease.worker) {
      return { status: "error", error: "lease_not_open" };
    }
    if (!(bytes instanceof Uint8Array) || bytes.byteLength === 0 || bytes.byteLength > MAX_SERIAL_BYTES) {
      return { status: "error", error: "invalid_bytes" };
    }
    try {
      await lease.worker.request("write", { bytes: new Uint8Array(bytes) });
      return { status: "ok" };
    } catch (failure) {
      const code = normalizeSerialWorkerError(failure, "serial_write_failed");
      await releaseLeaseRecord(lease, code);
      return { status: "error", error: code };
    }
  }

  /**
   * Atomically hand off an already-open serial lease from one owner (e.g. probe)
   * to a confirmed enabled plugin instance without closing and reopening the port.
   * Immediately invalidates the previous lease handle and advances the generation.
   */
  async function handoffLease(event, leaseHandle, { nextOwnerInstanceId, trailingBytes } = {}) {
    const { lease, error } = validateLeaseAccess(event, leaseHandle);
    if (error) return { status: "error", error };
    if (!isValidOwnerInstanceId(nextOwnerInstanceId)) {
      return { status: "error", error: "invalid_owner" };
    }
    if (lease.openState !== "open" || !lease.worker || lease.worker.terminated || lease.worker.stopping) {
      return { status: "error", error: "lease_not_open" };
    }

    let safeTrailing = null;
    if (trailingBytes instanceof Uint8Array && trailingBytes.byteLength > 0) {
      if (trailingBytes.byteLength > MAX_HANDOFF_BUFFER_BYTES) {
        return { status: "error", error: "handoff_buffer_too_large" };
      }
      safeTrailing = new Uint8Array(trailingBytes);
    }

    // Atomic ownership transfer: invalidate old handle immediately and re-key the same open worker.
    leasesByHandle.delete(lease.handle);
    generationCounter += 1;
    const nextHandle = createOpaqueHandle();
    lease.handle = nextHandle;
    lease.ownerInstanceId = nextOwnerInstanceId;
    lease.generation = generationCounter;
    leasesByHandle.set(nextHandle, lease);

    if (safeTrailing) {
      emitLeaseEvent(lease, { type: "data", data: safeTrailing });
    }

    return {
      status: "ok",
      leaseHandle: nextHandle,
      ownerInstanceId: nextOwnerInstanceId,
      generation: lease.generation,
      displayLabel: lease.displayLabel,
    };
  }

  async function closeLease(event, leaseHandle) {
    const { lease, error } = validateLeaseAccess(event, leaseHandle);
    if (error) return { status: "error", error };
    await releaseLeaseRecord(lease, "closed_by_owner");
    return { status: "ok" };
  }

  async function releaseOwner(event, ownerInstanceId) {
    if (!isTrustedIpcSender(event)) {
      return { status: "error", error: "untrusted_sender" };
    }
    if (!isValidOwnerInstanceId(ownerInstanceId)) {
      return { status: "error", error: "invalid_owner" };
    }
    const matching = Array.from(leasesByHandle.values()).filter(
      (lease) => lease.webContents === event.sender && lease.ownerInstanceId === ownerInstanceId,
    );
    await Promise.all(matching.map((lease) => releaseLeaseRecord(lease, "owner_revoked")));
    return { status: "ok", releasedCount: matching.length };
  }

  async function releaseByWebContentsId(webContentsId, reason) {
    if (selectionInFlight) {
      selectionInFlight.abort();
      selectionInFlight = null;
    }
    const matching = Array.from(leasesByHandle.values()).filter(
      (lease) => lease.webContentsId === webContentsId,
    );
    await Promise.all(matching.map((lease) => releaseLeaseRecord(lease, reason)));
    const watcher = watchedSenders.get(webContentsId);
    watcher?.detach();
  }

  async function dispose() {
    if (selectionInFlight) {
      selectionInFlight.abort();
      selectionInFlight = null;
    }
    const all = Array.from(leasesByHandle.values());
    await Promise.all(all.map((lease) => releaseLeaseRecord(lease, "bridge_disposed")));
    for (const watcher of Array.from(watchedSenders.values())) {
      watcher.detach();
    }
  }

  function install(ipcMain) {
    ipcMain.handle("workshop-serial-status", getStatus);
    ipcMain.handle("workshop-serial-request-lease", requestLease);
    ipcMain.handle("workshop-serial-open", openLease);
    ipcMain.handle("workshop-serial-write", writeLease);
    ipcMain.handle("workshop-serial-handoff", handoffLease);
    ipcMain.handle("workshop-serial-close", closeLease);
    ipcMain.handle("workshop-serial-release-owner", releaseOwner);
  }

  return {
    install,
    dispose,
    getStatus,
    requestLease,
    openLease,
    writeLease,
    handoffLease,
    closeLease,
    releaseOwner,
    releaseByWebContentsId,
    isNativePathActive: () => availability.status !== "unavailable",
  };
}

module.exports = {
  SERIAL_EVENT_CHANNEL,
  MAX_HANDOFF_BUFFER_BYTES,
  normalizeEndpointKey,
  formatSafePortLabel,
  createNativeSerialBridge,
};
