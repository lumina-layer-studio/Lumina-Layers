"use strict";

const { randomBytes } = require("node:crypto");
const {
  SerialWorkerClient,
  MAX_SERIAL_BYTES,
  DEFAULT_OPERATION_MS,
  normalizeSerialWorkerError,
} = require("./serial-worker-client.cjs");

const LEASE_EVENT_CHANNEL_PREFIX = "workshop-serial-lease:";
const MAX_HANDOFF_BUFFER_BYTES = 256 * 1024;
const DEFAULT_SELECTION_TTL_MS = 30_000;
const OWNER_ID_PATTERN = /^[a-zA-Z0-9._:@/#-]{1,128}$/;

function createOpaqueHandle() {
  return randomBytes(24).toString("base64url");
}

function leaseEventChannel(leaseHandle) {
  return `${LEASE_EVENT_CHANNEL_PREFIX}${leaseHandle}`;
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

function buildEndpointFingerprint(portInfo, platform = process.platform) {
  if (!portInfo || typeof portInfo !== "object") return "";
  return JSON.stringify([
    normalizeEndpointKey(portInfo.path, platform),
    portInfo.vendorId ?? "",
    portInfo.productId ?? "",
    portInfo.manufacturer ?? "",
    portInfo.friendlyName ?? "",
    portInfo.serialNumber ?? "",
  ]);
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
 * - No global broadcast channel: events are routed exclusively to the per-lease unguessable
 *   channel `workshop-serial-lease:<handle>` without leaking `leaseHandle` in event payloads.
 * - Leases are bound to (endpointKey, endpointFingerprint, webContents, senderFrame, frameUrl,
 *   ownerInstanceId, generation) and host-verified authorization.
 * - Endpoint lock is retained across `close` and worker `exit` — never released early.
 * - Selected-but-unopened leases carry a short TTL and endpoint fingerprint check before open.
 * - Supports atomic fast-handoff with bounded byte buffering until the new owner calls
 *   `resumeLease(nextHandle)` after subscribing, guaranteeing zero dropped bytes.
 * - `getStatus` only probes binding availability (never triggers port enumeration `list()`).
 */
function createNativeSerialBridge({
  isTrustedIpcSender,
  pickPort,
  spawnWorker,
  authorizeOwner = null,
  operationMs = DEFAULT_OPERATION_MS,
  selectionTtlMs = DEFAULT_SELECTION_TTL_MS,
  verifyEndpointBeforeOpen = true,
  platform = process.platform,
}) {
  /** @type {Map<string, any>} leaseHandle -> leaseRecord */
  const leasesByHandle = new Map();
  /** @type {Map<string, any>} endpointKey -> leaseRecord (held until close + exit complete) */
  const leasesByEndpoint = new Map();
  /** @type {Map<number, { webContents: any, detach: () => void }>} */
  const watchedSenders = new Map();

  let selectionInFlight = null;
  let generationCounter = 0;
  let availability = { status: "uninitialized", error: null };

  function clearSelectionTimer(lease) {
    if (lease?.selectionTimer) {
      clearTimeout(lease.selectionTimer);
      lease.selectionTimer = null;
    }
  }

  function emitScopedEvent(webContents, handle, eventPayload) {
    if (!handle || !webContents || webContents.isDestroyed?.()) return;
    try {
      webContents.send(leaseEventChannel(handle), eventPayload);
    } catch {
      // Renderer may be gone; cleanup handlers reclaim the lease.
    }
  }

  function emitLeaseEvent(lease, eventPayload) {
    if (!lease || lease.released || lease.closing) return;
    if (lease.handoffPending && eventPayload.type === "data") {
      // Buffer arriving bytes while waiting for the new owner to subscribe & resume.
      const chunk = eventPayload.data instanceof Uint8Array
        ? new Uint8Array(eventPayload.data)
        : null;
      if (!chunk || chunk.byteLength === 0) return;
      if (lease.handoffBufferedBytes + chunk.byteLength > MAX_HANDOFF_BUFFER_BYTES) {
        void releaseLeaseRecord(lease, "serial_data_overflow", { notify: true });
        return;
      }
      lease.handoffQueue.push(chunk);
      lease.handoffBufferedBytes += chunk.byteLength;
      return;
    }
    emitScopedEvent(lease.webContents, lease.handle, {
      generation: lease.generation,
      ...eventPayload,
    });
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
    if (!lease || lease.released || lease.closing) {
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

  async function checkOwnerAuthorized({ event, ownerInstanceId, operation, lease = null, authContext = null }) {
    if (!isValidOwnerInstanceId(ownerInstanceId)) {
      return { ok: false, error: "invalid_owner" };
    }
    if (typeof authorizeOwner !== "function") {
      // Fail-closed: NEVER allow serial operations without a host-provided owner authorizer.
      return { ok: false, error: "serial_owner_authorizer_missing" };
    }
    try {
      const result = await authorizeOwner({
        event,
        ownerInstanceId,
        operation,
        lease,
        authContext,
      });
      if (result === true || result?.ok === true) {
        return { ok: true, error: null };
      }
      return { ok: false, error: result?.error || "serial_owner_unauthorized" };
    } catch {
      return { ok: false, error: "serial_owner_unauthorized" };
    }
  }

  function isOwnerStillActiveSync(event, ownerInstanceId) {
    if (typeof authorizeOwner?.isOwnerActive !== "function") {
      return true;
    }
    return authorizeOwner.isOwnerActive(ownerInstanceId, event?.sender?.id ?? null);
  }

  function createWorkerClient(callbacks = {}) {
    const child = spawnWorker();
    return new SerialWorkerClient({
      child,
      operationMs,
      ...callbacks,
    });
  }

  /**
   * Check native `serialport` binding availability WITHOUT triggering port enumeration (`list()`).
   */
  async function probeAvailabilityOnly() {
    let client;
    try {
      client = createWorkerClient();
      await client.waitReady();
      availability = { status: "ready", error: null };
      await client.terminate("probe_done");
      return { ok: true, error: null };
    } catch (error) {
      const code = normalizeSerialWorkerError(error, "serial_worker_failed");
      if (code === "serial_binding_missing") {
        availability = { status: "unavailable", error: "serial_binding_missing" };
      }
      await client?.terminate(code);
      return { ok: false, error: code };
    }
  }

  async function listPorts() {
    let client;
    try {
      client = createWorkerClient();
      await client.waitReady();
      const ports = await client.request("list");
      availability = { status: "ready", error: null };
      await client.terminate("list_done");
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
      const check = await probeAvailabilityOnly();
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

  async function requestLease(event, { ownerInstanceId, authContext } = {}) {
    if (!isTrustedIpcSender(event)) {
      return { status: "error", error: "untrusted_sender" };
    }
    const auth = await checkOwnerAuthorized({
      event,
      ownerInstanceId,
      operation: "request_lease",
      authContext,
    });
    if (!auth.ok) {
      return { status: "error", error: auth.error };
    }
    if (selectionInFlight) {
      return { status: "error", error: "selection_in_progress" };
    }

    const controller = new AbortController();
    const pendingSelection = {
      controller,
      ownerInstanceId,
      webContentsId: event.sender?.id ?? -1,
      cancelledByRevocation: false,
    };
    selectionInFlight = pendingSelection;
    const frame = event.senderFrame;
    const frameUrl = frame?.url;
    watchSender(event.sender);
    const waitInvalid = () => {
      if (pendingSelection.cancelledByRevocation) {
        return { status: "error", error: "serial_owner_unauthorized" };
      }
      if (
        controller.signal.aborted
        || !isTrustedIpcSender(event)
        || event.senderFrame !== frame
        || frame?.url !== frameUrl
      ) {
        return { status: "cancelled" };
      }
      return null;
    };

    try {
      const listed = await listPorts();
      if (!listed.ok) {
        return { status: "error", error: listed.error };
      }
      const listedInvalid = waitInvalid();
      if (listedInvalid) return listedInvalid;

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

      const picked = await pickPort(event, pickerItems, controller.signal);
      const pickedInvalid = waitInvalid();
      if (pickedInvalid) return pickedInvalid;

      if (picked && typeof picked === "object") {
        if (picked.status === "no_ports") {
          return { status: "error", error: "serial_no_ports" };
        }
        if (picked.status === "all_ports_busy") {
          return { status: "error", error: "serial_all_ports_busy" };
        }
        if (picked.status === "cancelled") {
          return { status: "cancelled" };
        }
      }

      const selectedPath =
        typeof picked === "string"
          ? picked
          : picked && typeof picked === "object" && picked.status === "selected" && typeof picked.path === "string"
            ? picked.path
            : null;
      if (!selectedPath) {
        return { status: "cancelled" };
      }

      // Re-verify owner authorization AFTER picker resolves and BEFORE minting any lease
      // so revocations occurring while the picker dialog was open are strictly enforced.
      const postPickAuth = await checkOwnerAuthorized({
        event,
        ownerInstanceId,
        operation: "request_lease",
        authContext,
      });
      if (!postPickAuth.ok) {
        return { status: "error", error: postPickAuth.error };
      }
      if (!isOwnerStillActiveSync(event, ownerInstanceId)) {
        return { status: "error", error: "serial_owner_unauthorized" };
      }
      const authorizedInvalid = waitInvalid();
      if (authorizedInvalid) return authorizedInvalid;

      const chosen = listed.ports.find((item) => item.path === selectedPath);
      if (!chosen) {
        return { status: "error", error: "invalid_port_selection" };
      }

      const endpointKey = normalizeEndpointKey(chosen.path, platform);
      const existing = leasesByEndpoint.get(endpointKey);
      if (existing && !existing.released) {
        if (existing.faulted) {
          return {
            status: "error",
            error: "port_faulted_worker_stuck",
            ownerInstanceId: existing.ownerInstanceId,
          };
        }
        // Endpoint is still held (including while closing/exiting).
        return {
          status: "busy",
          error: "serial_port_busy",
          ownerInstanceId: existing.ownerInstanceId,
        };
      }

      generationCounter += 1;
      const handle = createOpaqueHandle();
      const now = Date.now();
      const lease = {
        handle,
        endpointKey,
        endpointFingerprint: buildEndpointFingerprint(chosen, platform),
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
        selectedAt: now,
        expiresAt: now + selectionTtlMs,
        selectionTimer: null,
        handoffPending: false,
        handoffQueue: [],
        handoffBufferedBytes: 0,
        closing: false,
        faulted: false,
        released: false,
        releasePromise: null,
      };

      lease.selectionTimer = setTimeout(() => {
        if (lease.openState === "idle" && !lease.closing && !lease.released) {
          void releaseLeaseRecord(lease, "selection_expired", { notify: true });
        }
      }, selectionTtlMs);
      lease.selectionTimer.unref?.();

      leasesByHandle.set(handle, lease);
      leasesByEndpoint.set(endpointKey, lease);

      return {
        status: "leased",
        leaseHandle: handle,
        ownerInstanceId,
        generation: lease.generation,
        displayLabel: lease.displayLabel,
        expiresAt: lease.expiresAt,
      };
    } catch (error) {
      return {
        status: "error",
        error: normalizeSerialWorkerError(error, "serial_list_failed"),
      };
    } finally {
      if (selectionInFlight === pendingSelection) {
        selectionInFlight = null;
      }
    }
  }

  async function releaseLeaseRecord(lease, reason = "closed", { notify = false } = {}) {
    if (!lease || lease.released) return;
    if (lease.releasePromise) {
      return lease.releasePromise;
    }

    lease.closing = true;
    clearSelectionTimer(lease);
    const staleHandle = lease.handle;
    const staleGen = lease.generation;
    leasesByHandle.delete(lease.handle);
    // CRITICAL: Do NOT delete leasesByEndpoint here! Keep the endpoint lock until
    // close acknowledges and worker exits so no concurrent open can race on COM/tty.
    lease.openState = "closing";
    lease.handoffPending = false;
    lease.handoffQueue = [];
    lease.handoffBufferedBytes = 0;

    const worker = lease.worker;
    lease.worker = null;

    lease.releasePromise = (async () => {
      let termResult;
      try {
        if (worker) {
          try {
            if (!worker.stopping && !worker.terminated) {
              await worker.request("close");
            }
          } catch {
            // Termination still releases the port if graceful close fails.
          } finally {
            termResult = await worker.terminate(reason);
          }
        }
      } finally {
        const portActuallyReleased = !worker || worker.exited;
        if (portActuallyReleased) {
          lease.faulted = false;
          lease.released = true;
          if (leasesByEndpoint.get(lease.endpointKey) === lease) {
            leasesByEndpoint.delete(lease.endpointKey);
          }
        } else {
          // A close ACK alone cannot release the endpoint. Hold the lock
          // in faulted state until the OS process actually emits `exit`.
          lease.openState = "faulted";
          lease.faulted = true;
          lease.released = false;
          if (termResult?.exitPromise && typeof termResult.exitPromise.then === "function") {
            void termResult.exitPromise.then(() => {
              lease.faulted = false;
              lease.released = true;
              if (leasesByEndpoint.get(lease.endpointKey) === lease) {
                leasesByEndpoint.delete(lease.endpointKey);
              }
            });
          }
        }
        if (notify) {
          emitScopedEvent(lease.webContents, staleHandle, {
            generation: staleGen,
            type: "closed",
            reason: portActuallyReleased ? reason : "port_faulted_worker_stuck",
          });
        }
      }
      return { faulted: Boolean(lease.faulted) };
    })();

    return lease.releasePromise;
  }

  async function openLease(event, leaseHandle, options = {}) {
    const { lease, error } = validateLeaseAccess(event, leaseHandle);
    if (error) return { status: "error", error };
    const openAuth = await checkOwnerAuthorized({
      event,
      ownerInstanceId: lease.ownerInstanceId,
      operation: "open_lease",
    });
    if (!openAuth.ok) {
      await releaseLeaseRecord(lease, "owner_revoked");
      return { status: "error", error: openAuth.error };
    }
    if (
      lease.closing
      || lease.released
      || leasesByHandle.get(leaseHandle) !== lease
      || !isOwnerStillActiveSync(event, lease.ownerInstanceId)
    ) {
      await releaseLeaseRecord(lease, "owner_revoked");
      return { status: "error", error: "serial_owner_unauthorized" };
    }
    if (lease.openState === "open" || lease.openState === "opening") {
      return { status: "error", error: "lease_already_open" };
    }
    if (Date.now() > lease.expiresAt) {
      await releaseLeaseRecord(lease, "selection_expired");
      return { status: "error", error: "lease_selection_expired" };
    }

    clearSelectionTimer(lease);
    lease.openState = "opening";
    const baudRate = Number.isInteger(options?.baudRate) && options.baudRate > 0 ? options.baudRate : 115200;

    let worker;
    try {
      worker = createWorkerClient({
        onData: (bytes) => {
          emitLeaseEvent(lease, { type: "data", data: bytes });
        },
        onClosed: () => {
          if (!lease.closing && !lease.released) {
            void releaseLeaseRecord(lease, "port_closed", { notify: true });
          }
        },
        onError: (code) => {
          if (!lease.closing && !lease.released) {
            const staleHandle = lease.handle;
            const staleGen = lease.generation;
            void releaseLeaseRecord(lease, code).then(() => {
              emitScopedEvent(lease.webContents, staleHandle, {
                generation: staleGen,
                type: "error",
                error: code,
              });
            });
          }
        },
      });
      lease.worker = worker;

      // Verify the selected endpoint still refers to the same physical device before opening.
      if (verifyEndpointBeforeOpen) {
        const currentPorts = await worker.request("list");
        if (Array.isArray(currentPorts) && currentPorts.length > 0) {
          const match = currentPorts.find(
            (item) => normalizeEndpointKey(item.path, platform) === lease.endpointKey,
          );
          if (!match || buildEndpointFingerprint(match, platform) !== lease.endpointFingerprint) {
            await releaseLeaseRecord(lease, "serial_endpoint_changed");
            return { status: "error", error: "serial_endpoint_changed" };
          }
        }
      }

      if (
        lease.closing
        || lease.released
        || leasesByHandle.get(leaseHandle) !== lease
        || !isOwnerStillActiveSync(event, lease.ownerInstanceId)
      ) {
        await releaseLeaseRecord(lease, "owner_revoked");
        return { status: "error", error: "serial_owner_unauthorized" };
      }

      await worker.request("open", { path: lease.path, baudRate });
      if (
        lease.closing
        || lease.released
        || leasesByHandle.get(leaseHandle) !== lease
        || !isOwnerStillActiveSync(event, lease.ownerInstanceId)
      ) {
        try {
          await worker.request("close");
        } catch {
          // Best effort before terminate.
        }
        await worker.terminate("late_open_closed");
        await releaseLeaseRecord(lease, "owner_revoked");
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
    if (!isOwnerStillActiveSync(event, lease.ownerInstanceId)) {
      await releaseLeaseRecord(lease, "owner_revoked");
      return { status: "error", error: "serial_owner_unauthorized" };
    }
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
   * Pause live IPC emission on an open lease before handoff so any new bytes
   * arriving from the worker are buffered in FIFO order in `lease.handoffQueue`
   * while the renderer drains any in-flight IPC events on the old channel.
   */
  async function pauseLease(event, leaseHandle) {
    const { lease, error } = validateLeaseAccess(event, leaseHandle);
    if (error) return { status: "error", error };
    if (lease.openState !== "open" || !lease.worker || lease.worker.terminated || lease.worker.stopping) {
      return { status: "error", error: "lease_not_open" };
    }
    lease.handoffPending = true;
    return {
      status: "ok",
      generation: lease.generation,
      bufferedCount: lease.handoffQueue.length,
    };
  }

  /**
   * Atomically hand off an already-open serial lease from one owner (e.g. probe)
   * to a confirmed enabled plugin instance without closing and reopening the port.
   *
   * Buffers `trailingBytes` and any bytes arriving during the handoff window until
   * the new owner subscribes to `workshop-serial-lease:<nextHandle>` and invokes
   * `resumeLease(nextHandle)`, guaranteeing strict in-order zero-loss delivery.
   */
  async function handoffLease(
    event,
    leaseHandle,
    { nextOwnerInstanceId, trailingBytes, authContext } = {},
  ) {
    const { lease, error } = validateLeaseAccess(event, leaseHandle);
    if (error) return { status: "error", error };

    const sourceHandle = leaseHandle;
    const isStillSourceLease = () =>
      !lease.closing
      && !lease.released
      && leasesByHandle.get(sourceHandle) === lease
      && lease.handle === sourceHandle;

    const auth = await checkOwnerAuthorized({
      event,
      ownerInstanceId: nextOwnerInstanceId,
      operation: "handoff",
      lease,
      authContext,
    });
    if (!auth.ok) {
      if (isStillSourceLease()) {
        await releaseLeaseRecord(lease, auth.error || "serial_owner_unauthorized", { notify: true });
      }
      return { status: "error", error: auth.error };
    }
    if (!isOwnerStillActiveSync(event, nextOwnerInstanceId)) {
      if (isStillSourceLease()) {
        await releaseLeaseRecord(lease, "owner_revoked", { notify: true });
      }
      return { status: "error", error: "serial_owner_unauthorized" };
    }
    if (
      !isStillSourceLease()
      || !isTrustedIpcSender(event)
      || event.sender !== lease.webContents
    ) {
      return { status: "error", error: "lease_released" };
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

    // Atomic ownership transfer: invalidate old handle immediately and preserve any
    // bytes already buffered while paused AFTER `safeTrailing` for strict FIFO order.
    const alreadyBuffered = lease.handoffPending ? lease.handoffQueue : [];
    let totalBufferedBytes = safeTrailing ? safeTrailing.byteLength : 0;
    for (const chunk of alreadyBuffered) {
      totalBufferedBytes += chunk.byteLength;
    }
    if (totalBufferedBytes > MAX_HANDOFF_BUFFER_BYTES) {
      return { status: "error", error: "handoff_buffer_too_large" };
    }

    leasesByHandle.delete(lease.handle);
    generationCounter += 1;
    const nextHandle = createOpaqueHandle();
    lease.handle = nextHandle;
    lease.ownerInstanceId = nextOwnerInstanceId;
    lease.generation = generationCounter;
    lease.handoffPending = true;
    lease.handoffQueue = safeTrailing ? [safeTrailing, ...alreadyBuffered] : [...alreadyBuffered];
    lease.handoffBufferedBytes = totalBufferedBytes;
    leasesByHandle.set(nextHandle, lease);

    return {
      status: "ok",
      leaseHandle: nextHandle,
      ownerInstanceId: nextOwnerInstanceId,
      generation: lease.generation,
      displayLabel: lease.displayLabel,
    };
  }

  /**
   * Called by the new owner AFTER subscribing to `workshop-serial-lease:<leaseHandle>`
   * to flush any buffered handoff/trailing bytes in FIFO order and resume live streaming.
   */
  async function resumeLease(event, leaseHandle) {
    const { lease, error } = validateLeaseAccess(event, leaseHandle);
    if (error) return { status: "error", error };
    if (!isOwnerStillActiveSync(event, lease.ownerInstanceId)) {
      await releaseLeaseRecord(lease, "owner_revoked");
      return { status: "error", error: "serial_owner_unauthorized" };
    }
    if (!lease.handoffPending) {
      return { status: "ok", flushedCount: 0 };
    }
    const queued = lease.handoffQueue;
    lease.handoffQueue = [];
    lease.handoffBufferedBytes = 0;
    lease.handoffPending = false;
    for (const chunk of queued) {
      emitScopedEvent(lease.webContents, lease.handle, {
        generation: lease.generation,
        type: "data",
        data: chunk,
      });
    }
    return { status: "ok", flushedCount: queued.length };
  }

  async function closeLease(event, leaseHandle) {
    const { lease, error } = validateLeaseAccess(event, leaseHandle);
    if (error) return { status: "error", error };
    const outcome = await releaseLeaseRecord(lease, "closed_by_owner");
    if (outcome?.faulted) {
      return { status: "error", error: "port_faulted_worker_stuck" };
    }
    return { status: "ok" };
  }

  async function releaseOwnerByHost(ownerInstanceId, reason = "owner_revoked") {
    if (selectionInFlight && selectionInFlight.ownerInstanceId === ownerInstanceId) {
      selectionInFlight.cancelledByRevocation = true;
      selectionInFlight.controller.abort();
    }
    const matching = Array.from(leasesByHandle.values()).filter(
      (lease) => lease.ownerInstanceId === ownerInstanceId,
    );
    await Promise.all(matching.map((lease) => releaseLeaseRecord(lease, reason, { notify: true })));
    return { status: "ok", releasedCount: matching.length };
  }

  async function releaseOwner(event, ownerInstanceId) {
    if (!isTrustedIpcSender(event)) {
      return { status: "error", error: "untrusted_sender" };
    }
    const auth = await checkOwnerAuthorized({
      event,
      ownerInstanceId,
      operation: "release_owner",
    });
    if (!auth.ok) {
      return { status: "error", error: auth.error };
    }
    if (
      selectionInFlight
      && selectionInFlight.ownerInstanceId === ownerInstanceId
      && selectionInFlight.webContentsId === (event.sender?.id ?? -1)
    ) {
      selectionInFlight.cancelledByRevocation = true;
      selectionInFlight.controller.abort();
    }
    const matching = Array.from(leasesByHandle.values()).filter(
      (lease) => lease.webContents === event.sender && lease.ownerInstanceId === ownerInstanceId,
    );
    await Promise.all(matching.map((lease) => releaseLeaseRecord(lease, "owner_revoked")));
    return { status: "ok", releasedCount: matching.length };
  }

  async function releaseByWebContentsId(webContentsId, reason) {
    if (selectionInFlight && selectionInFlight.webContentsId === webContentsId) {
      selectionInFlight.controller.abort();
      selectionInFlight = null;
    }
    const matching = Array.from(leasesByEndpoint.values()).filter(
      (lease) => lease.webContentsId === webContentsId && !lease.released,
    );
    await Promise.all(matching.map((lease) => releaseLeaseRecord(lease, reason)));
    const watcher = watchedSenders.get(webContentsId);
    watcher?.detach();
  }

  async function dispose() {
    if (selectionInFlight) {
      selectionInFlight.controller.abort();
      selectionInFlight = null;
    }
    const all = Array.from(leasesByEndpoint.values()).filter((lease) => !lease.released);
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
    ipcMain.handle("workshop-serial-pause-lease", pauseLease);
    ipcMain.handle("workshop-serial-handoff", handoffLease);
    ipcMain.handle("workshop-serial-resume-lease", resumeLease);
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
    pauseLease,
    handoffLease,
    resumeLease,
    closeLease,
    releaseOwner,
    releaseOwnerByHost,
    releaseByWebContentsId,
    isNativePathActive: () => availability.status !== "unavailable",
  };
}

/**
 * Host-side serial owner authorization table for Electron main process.
 * Only allows the host probe owner (for request/release) or actively registered,
 * host-verified Workshop v3 plugin instances whose signed catalog / installed
 * manifest explicitly declares `serial` capability.
 *
 * Renderer-supplied `capabilities` are NEVER trusted; granted capabilities MUST
 * come from `verifyPluginOwner`. When `issueHostOwnerId` is true (production
 * main process), the host mints a random webContents-bound `ownerInstanceId`
 * rather than trusting a renderer-supplied ID.
 */
function evaluateInstalledSerialPluginOwner(catalog, { moduleId, version } = {}) {
  if (!catalog || typeof catalog !== "object") {
    return { ok: false, error: "catalog_unavailable" };
  }
  const inst = catalog.installed?.[moduleId];
  if (!inst || !inst.enabled || inst.version !== version) {
    return { ok: false, error: "serial_owner_not_active" };
  }
  const declaredCaps = [];
  for (const field of [inst.required_capabilities, inst.optional_capabilities]) {
    if (!Array.isArray(field)) continue;
    for (const cap of field) {
      if (typeof cap === "string" && !declaredCaps.includes(cap)) {
        declaredCaps.push(cap);
      }
    }
  }
  if (!declaredCaps.includes("serial")) {
    return { ok: false, error: "serial_capability_not_declared" };
  }
  return { ok: true, grantedCapabilities: declaredCaps };
}

function createHostSerialOwnerAuthorizer({
  probeOwnerId = "host.hardware-probe",
  verifyPluginOwner = null,
  issueHostOwnerId = false,
} = {}) {
  const registeredOwners = new Map();
  let nextRegistrationToken = 0;

  function normalizeGrantedCapabilities(verified) {
    if (!verified || typeof verified !== "object") return null;
    if (!Array.isArray(verified.grantedCapabilities)) return null;
    return new Set(verified.grantedCapabilities.filter((c) => typeof c === "string"));
  }

  async function registerOwner({ ownerInstanceId = null, moduleId, version, webContentsId = null } = {}) {
    if (typeof moduleId !== "string" || !moduleId || typeof version !== "string" || !version) {
      return { ok: false, error: "invalid_owner_metadata" };
    }
    if (typeof verifyPluginOwner !== "function") {
      return { ok: false, error: "serial_owner_verifier_missing" };
    }

    const verified = await verifyPluginOwner({ moduleId, version, webContentsId });
    if (!(verified && verified.ok === true)) {
      return { ok: false, error: verified?.error || "serial_owner_verification_failed" };
    }

    const grantedCaps = normalizeGrantedCapabilities(verified);
    if (!grantedCaps || !grantedCaps.has("serial")) {
      return { ok: false, error: "serial_capability_not_declared" };
    }

    let boundOwnerId;
    if (issueHostOwnerId) {
      boundOwnerId = `host-serial:${moduleId}@${version}:${randomBytes(12).toString("hex")}`;
    } else {
      if (!isValidOwnerInstanceId(ownerInstanceId) || ownerInstanceId === probeOwnerId) {
        return { ok: false, error: "invalid_owner" };
      }
      boundOwnerId = ownerInstanceId;
    }

    nextRegistrationToken += 1;
    registeredOwners.set(boundOwnerId, {
      registrationToken: nextRegistrationToken,
      moduleId,
      version,
      grantedCapabilities: grantedCaps,
      webContentsId: typeof webContentsId === "number" ? webContentsId : null,
      active: true,
    });
    return {
      ok: true,
      error: null,
      ownerInstanceId: boundOwnerId,
      grantedCapabilities: Array.from(grantedCaps),
    };
  }

  function revokeOwner(ownerInstanceId, { webContentsId = null } = {}) {
    if (typeof ownerInstanceId !== "string" || !ownerInstanceId || ownerInstanceId === probeOwnerId) {
      return { ok: false, error: "invalid_owner" };
    }
    const entry = registeredOwners.get(ownerInstanceId);
    if (!entry) {
      return { ok: false, error: "serial_owner_not_found" };
    }
    if (
      entry.webContentsId !== null
      && typeof webContentsId === "number"
      && entry.webContentsId !== webContentsId
    ) {
      return { ok: false, error: "serial_owner_webcontents_mismatch" };
    }
    entry.active = false;
    registeredOwners.delete(ownerInstanceId);
    return { ok: true, error: null };
  }

  function revokeByWebContentsId(webContentsId) {
    if (typeof webContentsId !== "number") return [];
    const revoked = [];
    for (const [id, entry] of registeredOwners.entries()) {
      if (entry.webContentsId === webContentsId) {
        entry.active = false;
        registeredOwners.delete(id);
        revoked.push(id);
      }
    }
    return revoked;
  }

  function isOwnerActive(ownerInstanceId, webContentsId = null) {
    if (ownerInstanceId === probeOwnerId) return true;
    const entry = registeredOwners.get(ownerInstanceId);
    if (!entry || !entry.active || !entry.grantedCapabilities.has("serial")) {
      return false;
    }
    if (
      entry.webContentsId !== null
      && typeof webContentsId === "number"
      && entry.webContentsId !== webContentsId
    ) {
      return false;
    }
    return true;
  }

  async function authorizeOwner({ event = null, ownerInstanceId, operation }) {
    const callerWebContentsId = typeof event?.sender?.id === "number" ? event.sender.id : null;
    if (ownerInstanceId === probeOwnerId) {
      if (operation === "request_lease" || operation === "open_lease" || operation === "release_owner") {
        return { ok: true };
      }
      return { ok: false, error: "probe_owner_cannot_receive_handoff" };
    }
    const entry = registeredOwners.get(ownerInstanceId);
    if (!entry || !entry.active || !entry.grantedCapabilities.has("serial")) {
      return { ok: false, error: "serial_owner_unauthorized" };
    }
    if (
      entry.webContentsId !== null
      && callerWebContentsId !== null
      && entry.webContentsId !== callerWebContentsId
    ) {
      return { ok: false, error: "serial_owner_unauthorized" };
    }
    const expectedToken = entry.registrationToken;
    if (
      typeof verifyPluginOwner === "function"
      && (operation === "request_lease" || operation === "open_lease" || operation === "handoff")
    ) {
      const stillValid = await verifyPluginOwner({
        moduleId: entry.moduleId,
        version: entry.version,
        webContentsId: entry.webContentsId,
      });
      const liveEntry = registeredOwners.get(ownerInstanceId);
      if (
        !liveEntry
        || liveEntry !== entry
        || liveEntry.registrationToken !== expectedToken
        || !liveEntry.active
        || !liveEntry.grantedCapabilities.has("serial")
      ) {
        return { ok: false, error: "serial_owner_unauthorized" };
      }
      if (
        liveEntry.webContentsId !== null
        && callerWebContentsId !== null
        && liveEntry.webContentsId !== callerWebContentsId
      ) {
        return { ok: false, error: "serial_owner_unauthorized" };
      }
      const stillCaps = normalizeGrantedCapabilities(stillValid);
      if (!(stillValid && stillValid.ok === true && stillCaps && stillCaps.has("serial"))) {
        if (registeredOwners.get(ownerInstanceId) === liveEntry) {
          liveEntry.active = false;
          registeredOwners.delete(ownerInstanceId);
        }
        return { ok: false, error: stillValid?.error || "serial_owner_revoked" };
      }
    }
    return { ok: true };
  }
  authorizeOwner.isOwnerActive = isOwnerActive;

  return {
    registerOwner,
    revokeOwner,
    revokeByWebContentsId,
    authorizeOwner,
    hasOwner: (id, webContentsId = null) => {
      const entry = registeredOwners.get(id);
      if (!entry || !entry.active) return false;
      if (entry.webContentsId !== null && typeof webContentsId === "number") {
        return entry.webContentsId === webContentsId;
      }
      return true;
    },
    clear: () => registeredOwners.clear(),
  };
}

/**
 * Production port picker logic shared by `electron/main.cjs` and tests.
 * Distinguishes `no_ports`, `all_ports_busy`, `cancelled`, and `selected`.
 */
function createNativeSerialPortPicker({ showMessageBox, getLang = () => "en" }) {
  return async function pickNativeSerialPort(_event, ports, signal) {
    if (signal?.aborted) {
      return { status: "cancelled" };
    }
    if (!Array.isArray(ports) || ports.length === 0) {
      return { status: "no_ports" };
    }
    const available = ports.filter((item) => !item.busy);
    if (available.length === 0) {
      return { status: "all_ports_busy" };
    }
    const isZh = getLang() === "zh";
    const buttons = [
      ...available.map((item) => `${item.displayLabel} (${item.path})`),
      isZh ? "取消" : "Cancel",
    ];
    const cancelId = buttons.length - 1;
    const options = {
      type: "question",
      title: isZh ? "选择空闲测色设备" : "Select an idle colorimeter device",
      message: isZh
        ? "请选择要连接的空闲测色硬件串口"
        : "Choose an idle serial port for your colorimeter",
      detail: isZh
        ? "仅选择空闲测色设备，勿选正在打印的设备、烧录器或控制台。"
        : "Select only an idle colorimeter. Do not choose an active printer, programmer, or console.",
      buttons,
      cancelId,
      defaultId: cancelId,
      noLink: true,
    };
    const result = await showMessageBox(options);
    if (signal?.aborted || !result || result.response < 0 || result.response >= available.length) {
      return { status: "cancelled" };
    }
    return { status: "selected", path: available[result.response].path };
  };
}

module.exports = {
  LEASE_EVENT_CHANNEL_PREFIX,
  leaseEventChannel,
  MAX_HANDOFF_BUFFER_BYTES,
  DEFAULT_SELECTION_TTL_MS,
  normalizeEndpointKey,
  buildEndpointFingerprint,
  formatSafePortLabel,
  createNativeSerialBridge,
  evaluateInstalledSerialPluginOwner,
  createHostSerialOwnerAuthorizer,
  createNativeSerialPortPicker,
};
