import { createRandomUuid } from "../utils/randomId";
import { create } from "zustand";
import {
  getLuminaBoxSerialApi, LUMINA_BOX_USB_FILTERS, LuminaBoxLineDecoder,
  type LuminaBoxCaptureResult, type LuminaBoxFrame, type LuminaBoxMeasurement,
  type LuminaBoxSerialApi, type LuminaBoxSerialPort,
} from "../api/luminaBoxSerial";
import { LuminaBoxSerialTimeout, serialDeadline } from "../api/luminaBoxSerialDeadline";
import { BOX_LINK_TICK_MS, LuminaBoxLinkHealth } from "../api/luminaBoxLinkHealth";
import type { PanelCommand, PanelFrame } from "../api/luminaBoxPanel";

export type LuminaBoxSerialIssue = Exclude<LuminaBoxCaptureResult, "applied">
  | "unsupported" | "connection_failed" | "connection_lost" | "invalid_measurement" | "material_changed"
  | "operation_timeout" | "delivery_overflow" | "wrong_device" | "device_not_functioning" | "no_response";
type Receiver = (measurement: LuminaBoxMeasurement) => LuminaBoxCaptureResult | Promise<LuminaBoxCaptureResult>;
export interface LuminaBoxSerialStoreOptions {
  storageNamespace?: string;
  panelOnly?: boolean;
  panelMeasurements?: boolean;
}
type Mode = "unknown" | "handshaking" | "reliable" | "panel";
type Status = "disconnected" | "connecting" | "handshaking" | "connected" | "recovering" | "disconnecting";
type Trace = { at: number; event: string; measurementId?: string; detail?: string };
interface SerialState {
  status: Status; mode: Mode; issue: LuminaBoxSerialIssue | null;
  captureId: string; pendingCount: number; receivedBytes: number;
  receivedCount: number; lastMeasurement: LuminaBoxMeasurement | null;
  lastHeartbeatAt: number | null; lastError: string | null; trace: Trace[];
  connect: (receive: Receiver) => void;
  connectPanel: (port?: LuminaBoxSerialPort) => void;
  panelFrame: (PanelFrame & { receivedAt: number; liveReceivedAt?: number }) | null;
  sendPanel: (payload: PanelCommand) => boolean;
  disconnect: (issue?: LuminaBoxSerialIssue) => Promise<void>;
  resetCapture: () => void;
  replay: () => void;
}
export type LuminaBoxSerialDiagnosticSnapshot = Pick<SerialState,
  "status" | "mode" | "captureId" | "receivedBytes" | "receivedCount" | "pendingCount"
  | "lastHeartbeatAt" | "issue" | "lastError" | "trace">;
interface Connection {
  port: LuminaBoxSerialPort | null;
  verifiedBoot: string | null;
  cancelled: boolean;
  reader: ReadableStreamDefaultReader<Uint8Array> | null;
  writer: WritableStreamDefaultWriter<Uint8Array> | null;
  task: Promise<void> | null;
  writes: Promise<void>;
  timer: ReturnType<typeof setInterval> | null;
  health: LuminaBoxLinkHealth;
  pendingProbes: Set<string>;
  mode: Mode;
  fault: LuminaBoxSerialIssue | null;
  faultMessage: string | null;
  wasReliable: boolean;
  applyingIds: Set<string>;
  receiverFaults: number;
}
const SCOPE_KEY = "lumina-box-capture-scope-v1";
const RECEIPT_KEY = "lumina-box-applied-receipts-v1";
const OPERATION_MS = 2500;
// Space for multiple complete firmware JSONL frames (each is at most 3072 bytes).
const SERIAL_BUFFER_BYTES = 8192;
const REPLACEABLE_READ_ERRORS = new Set(["BreakError", "BufferOverrunError", "FramingError", "ParityError", "UnknownError"]);
const errorName = (error: unknown) => error instanceof Error || error instanceof DOMException ? error.name : "";
const developmentStores = new Set<{ getState: () => Pick<SerialState, "disconnect"> }>();
const makeConnection = (): Connection => ({
  port: null, verifiedBoot: null, cancelled: false, reader: null, writer: null, task: null, writes: Promise.resolve(),
  timer: null, health: new LuminaBoxLinkHealth(), pendingProbes: new Set(), mode: "unknown",
  fault: null, faultMessage: null, wasReliable: false, applyingIds: new Set<string>(), receiverFaults: 0,
});
const initialScope = (scopeKey: string) => {
  try {
    const scope = localStorage.getItem(scopeKey);
    if (scope && /^[A-Za-z0-9_-]{1,64}$/.test(scope)) return scope;
  } catch { /* In-memory capture remains usable when storage is unavailable. */ }
  return createRandomUuid();
};

/** Own one authorized port, scoped delivery acknowledgements and link health.
 * 管理一个已授权串口、按采集批次确认数据及连接健康状态。
 * Async receivers acknowledge only committed captures without blocking link health.
 * 异步接收方仅在采集数据保存成功后确认，不阻塞连接心跳。
 */
export function createLuminaBoxSerialStore(
  getApi: () => LuminaBoxSerialApi | null = getLuminaBoxSerialApi,
  options: LuminaBoxSerialStoreOptions = {},
) {
  const scopeKey = options.storageNamespace ? `${options.storageNamespace}-capture-scope-v1` : SCOPE_KEY;
  const receiptKey = options.storageNamespace ? `${options.storageNamespace}-applied-receipts-v1` : RECEIPT_KEY;
  let connection: Connection | null = null;
  let captureId = initialScope(scopeKey);
  let expectedDevice: string | null = null;
  const appliedIds = new Set<string>();
  let recoveryAttempts = 0;
  try {
    const receipt = JSON.parse(localStorage.getItem(receiptKey) ?? "null") as unknown;
    if (receipt && typeof receipt === "object") {
      const record = receipt as { captureId?: unknown; ids?: unknown; device?: unknown };
      if (record.captureId === captureId && Array.isArray(record.ids) && record.ids.length <= 512
        && record.ids.every(id => typeof id === "string" && id.length > 0 && id.length <= 128)) {
        record.ids.forEach(id => appliedIds.add(id as string));
        if (typeof record.device === "string" && /^[A-Za-z0-9_]{1,32}$/.test(record.device)) expectedDevice = record.device;
      }
    }
  } catch { /* A damaged receipt cache must not prevent capture. */ }

  const store = create<SerialState>((set, get) => {
    const trace = (event: string, measurementId?: string, detail?: string) => {
      set((state) => ({ trace: [...state.trace.slice(-39), { at: Date.now(), event, measurementId, detail }] }));
    };
    const persistReceipts = () => {
      try {
        localStorage.setItem(receiptKey, JSON.stringify({ captureId, ids: [...appliedIds], device: expectedDevice }));
        return true;
      } catch { trace("receipt_storage_failed"); return false; }
    };
    const rotate = () => {
      captureId = createRandomUuid();
      appliedIds.clear();
      try { localStorage.setItem(scopeKey, captureId); } catch { /* Best effort. */ }
      set({ captureId, pendingCount: 0, receivedCount: 0, lastMeasurement: null });
      persistReceipts();
      trace("capture_changed", undefined, captureId);
    };
    try { localStorage.setItem(scopeKey, captureId); } catch { /* Best effort. */ }

    const fail = (active: Connection, issue: LuminaBoxSerialIssue, error?: unknown) => {
      if (active.cancelled || active.fault || connection !== active) return;
      active.fault = issue;
      active.faultMessage = error instanceof Error ? error.message : issue;
      set({ status: "recovering", issue, lastError: active.faultMessage, panelFrame: null });
      trace("transport_failed", undefined, active.faultMessage);
      void active.reader?.cancel().catch(() => undefined);
    };
    const queueWrite = (active: Connection, type: string, measurementId: string | undefined,
      write: (writer: WritableStreamDefaultWriter<Uint8Array>) => Promise<void>) => {
      const queued = active.writes.then(async () => {
        if (active.cancelled || active.fault || !active.writer || active !== connection) return;
        await write(active.writer);
      }).catch((error: unknown) => {
        if (!active.cancelled && connection === active) {
          trace("command_failed", measurementId, JSON.stringify({ command: type,
            error: error instanceof Error ? error.message : String(error) }));
        }
        fail(active, error instanceof LuminaBoxSerialTimeout ? "operation_timeout" : "connection_lost", error);
      });
      active.writes = queued;
      return queued;
    };
    const command = (active: Connection, type: string, measurementId?: string) => {
      const scope = captureId;
      const probe = type === "hello" || type === "ping" ? `${type}:${scope}` : null;
      if (probe && active.pendingProbes.has(probe)) return;
      if (probe) active.pendingProbes.add(probe);
      const sent = queueWrite(active, type, measurementId, async (writer) => {
        if (scope !== captureId || (type === "hello" && active.mode !== "handshaking")) return;
        const payload = { protocol: "lumina-box", version: 3, type, capture_id: scope,
          ...(measurementId ? { measurement_id: measurementId } : {}) };
        await serialDeadline(writer.write(new TextEncoder().encode(JSON.stringify(payload) + "\n")), OPERATION_MS);
        if (type !== "ping") trace(type + "_sent", measurementId);
      });
      if (probe) void sent.then(() => { active.pendingProbes.delete(probe); });
    };
    const handshake = (active: Connection) => {
      active.mode = "handshaking";
      active.health.reset();
      set({ status: "handshaking", mode: "handshaking", lastHeartbeatAt: null });
      command(active, "hello");
    };

    const accept = (active: Connection, frame: LuminaBoxFrame, receive?: Receiver) => {
      if (frame.kind === "panel") {
        if (!options.panelOnly && (active.mode !== "reliable" || frame.frame.boot.split("-")[0] !== expectedDevice)) return;
        active.health.received();
        const previous = get().panelFrame;
        const panel = frame.frame;
        const receivedAt = Date.now();
        const repeated = previous?.boot === panel.boot && previous.live?.seq === panel.live?.seq;
        const liveReceivedAt = panel.live && repeated ? previous?.liveReceivedAt ?? previous?.receivedAt : receivedAt;
        set({ panelFrame: { ...panel, receivedAt, liveReceivedAt: panel.live ? liveReceivedAt : undefined },
          lastHeartbeatAt: receivedAt });
        if (options.panelOnly && active.verifiedBoot !== frame.frame.boot) {
          active.verifiedBoot = frame.frame.boot;
          void active.port?.confirmIdentity?.(frame.frame.boot).catch(() => trace("device_preference_failed"));
        }
        return;
      }
      if (options.panelOnly) {
        const boot = get().panelFrame?.boot;
        if (options.panelMeasurements && frame.kind === "measurement" && boot
          && frame.measurement.measurement_id.startsWith(boot + "-")) {
            active.health.received();
            set((state) => ({ lastMeasurement: frame.measurement, receivedCount: state.receivedCount + 1, lastHeartbeatAt: Date.now() }));
        }
        return;
      }
      if (!receive) return;
      if (frame.kind === "invalid") { set({ issue: "invalid_measurement" }); trace("frame_invalid"); return; }
      if (frame.kind === "ignored") return;
      if (frame.kind === "pong") {
        if (frame.captureId !== captureId) { trace("scope_ignored"); return; }
        const peer = frame.bootId.split("-")[0];
        if (expectedDevice && expectedDevice !== peer) { fail(active, "wrong_device"); return; }
        expectedDevice = peer;
        persistReceipts();
        if (active.mode === "handshaking") {
          trace("handshake_received", undefined, JSON.stringify({ bootId: frame.bootId, rxStats: frame.rxStats }));
        }
        const receiverFaults = Object.entries(frame.rxStats ?? {}).reduce((count, [field, value]) =>
          field === "rx_bytes" ? count : count + value, 0);
        if (frame.pendingCount !== get().pendingCount || frame.txFailures || receiverFaults !== active.receiverFaults) {
          trace("device_delivery_status", frame.lastMeasurementId,
            JSON.stringify({ pending: frame.pendingCount, ack: frame.lastAckId, txFailures: frame.txFailures,
              dropped: frame.droppedCount, rxStats: frame.rxStats }));
        }
        active.receiverFaults = receiverFaults;
        active.mode = "reliable";
        active.wasReliable = true;
        active.health.received();
        const recovered = get().issue === "connection_lost" || get().issue === "operation_timeout";
        set({ status: "connected", mode: "reliable", lastHeartbeatAt: Date.now(),
          pendingCount: frame.pendingCount, issue: frame.droppedCount ? "delivery_overflow" : recovered ? null : get().issue,
          ...(recovered ? { lastError: null } : {}) });
        return;
      }
      // Only acknowledged deliveries are accepted; a bare measurement line has no delivery guarantee.
      if (frame.kind !== "delivery") { trace("unacknowledged_frame_ignored"); return; }
      if (frame.captureId !== captureId || active.mode !== "reliable") { trace("scope_ignored"); return; }
      active.health.received();
      set({ lastHeartbeatAt: Date.now() });
      const id = frame.measurement.measurement_id;
      if (appliedIds.has(id)) {
        trace("duplicate_received", id);
        if (persistReceipts()) command(active, "ack", id);
        else { set({ issue: "storage_unavailable" }); command(active, "reject", id); }
        return;
      }
      if (active.applyingIds.has(id)) { trace("duplicate_pending", id); return; }
      active.applyingIds.add(id);
      const applicationScope = captureId;
      const complete = (result: LuminaBoxCaptureResult) => {
        active.applyingIds.delete(id);
        if (active.cancelled || active.fault || connection !== active || captureId !== applicationScope) return;
        if (result !== "applied") {
          set({ issue: result });
          trace("application_rejected", id, result);
          command(active, "reject", id);
          return;
        }
        appliedIds.add(id);
        if (appliedIds.size > 512) appliedIds.delete(appliedIds.values().next().value!);
        set((state) => ({ issue: state.issue === "delivery_overflow" ? state.issue : null,
          receivedCount: state.receivedCount + 1, lastMeasurement: frame.measurement }));
        trace("measurement_applied", id);
        recoveryAttempts = 0;
        if (persistReceipts()) command(active, "ack", id);
        else { set({ issue: "storage_unavailable" }); command(active, "reject", id); }
      };
      // Snapshot the receiver's capture context immediately; keep reading heartbeat frames.
      try {
        const result = receive(frame.measurement);
        if (typeof result === "string") complete(result);
        else void result.then(complete).catch((error: unknown) => {
          trace("application_failed", id, error instanceof Error ? error.message : String(error));
          complete("storage_unavailable");
        });
      } catch (error) {
        trace("application_failed", id, error instanceof Error ? error.message : String(error));
        complete("storage_unavailable");
      }
    };

    const read = async (active: Connection, port: LuminaBoxSerialPort, receive?: Receiver) => {
      let stream = port.readable;
      while (!active.cancelled && !active.fault && stream) {
        const reader = stream.getReader();
        const decoder = new LuminaBoxLineDecoder();
        active.reader = reader;
        try {
          while (!active.cancelled && !active.fault) {
            const { done, value } = await reader.read();
            if (active.cancelled || active.fault) break;
            if (done) throw new Error("serial_stream_ended");
            set((state) => ({ receivedBytes: state.receivedBytes + value.length }));
            for (const frame of decoder.push(value)) {
              if (active.cancelled || active.fault) break;
              accept(active, frame, receive);
            }
          }
        } catch (error) {
          if (active.cancelled || active.fault) break;
          const name = errorName(error);
          // Chromium replaces its receive stream after a nonfatal error. Lost
          // devices report NetworkError and have no replacement stream.
          const replacement = REPLACEABLE_READ_ERRORS.has(name) ? port.readable : null;
          if (!replacement || replacement === stream) throw error;
          stream = replacement;
          trace("reader_recovered", undefined, name);
        } finally {
          reader.releaseLock();
          active.reader = null;
        }
      }
      if (active.fault) throw new Error(active.fault);
      if (!active.cancelled) throw new Error("serial_stream_unavailable");
    };

    const run = async (active: Connection, api: LuminaBoxSerialApi, receive?: Receiver) => {
      let port: LuminaBoxSerialPort | null = null;
      let opened = false;
      let closed = false;
      const onDisconnect = () => fail(active, "connection_lost", new Error("serial_device_disconnected"));
      const onVisibility = () => active.health.reset();
      try {
        port = !options.panelOnly || api.discovery === "native"
          ? await api.requestPort()
          : await api.requestPort({ filters: LUMINA_BOX_USB_FILTERS });
        active.port = port;
        if (active.cancelled) return;
        const opening = port.open({ baudRate: 115200, bufferSize: SERIAL_BUFFER_BYTES });
        try { await serialDeadline(opening, port.openTimeoutMs ?? OPERATION_MS); }
        catch (error) {
          // Keep ownership until a late platform open is actually cleaned up.
          if (error instanceof LuminaBoxSerialTimeout) {
            fail(active, "operation_timeout", error);
            await opening;
            opened = true;
            return;
          }
          throw error;
        }
        opened = true;
        if (active.cancelled) return;
        active.writer = port.writable?.getWriter() ?? null;
        if (!active.writer) { fail(active, "connection_failed", new Error("serial_write_unavailable")); return; }
        if (options.panelOnly) {
          active.mode = "panel";
          active.health.reset();
          set({ status: "connected", mode: "panel" });
        } else handshake(active);
        port.addEventListener?.("disconnect", onDisconnect);
        globalThis.document?.addEventListener("visibilitychange", onVisibility);
        active.timer = setInterval(() => {
          if (active.cancelled || active.fault) return;
          const hidden = globalThis.document?.hidden === true;
          const now = active.health.tick(hidden);
          if (active.mode === "panel") {
            const frame = get().panelFrame;
            if (!hidden && active.health.panelExpired(now, frame)) {
              fail(active, frame ? "connection_lost" : "wrong_device", new Error("panel_reply_timeout"));
            }
          } else if (active.mode === "handshaking" && active.health.reliableExpired(now, true)) {
            // A known Box that stops answering is retried; a silent new port is not a Box.
            const known = expectedDevice !== null || active.wasReliable;
            if (known) active.mode = "reliable";
            fail(active, known ? "connection_lost" : "no_response", new Error("handshake_timeout"));
            return;
          } else if (active.mode === "handshaking") command(active, "hello");
          else if (active.mode === "reliable") {
            if (active.health.reliableExpired(now, false)) fail(active, "connection_lost", new Error("heartbeat_timeout"));
            else command(active, "ping");
          }
        }, BOX_LINK_TICK_MS);
        await read(active, port, receive);
      } catch (error) {
        if (!active.cancelled && connection === active) {
          const name = errorName(error);
          const issue = active.fault ?? (error instanceof LuminaBoxSerialTimeout ? "operation_timeout"
            : name === "SecurityError" || name === "NotSupportedError" ? "unsupported"
            : error instanceof Error && error.message === "serial_device_not_functioning" ? "device_not_functioning"
            : opened ? "connection_lost" : "connection_failed");
          const message = active.faultMessage ?? (error instanceof Error ? error.message : String(error));
          if (name !== "NotFoundError" && !active.fault) {
            if (opened) fail(active, issue, new Error(message));
            else {
              active.fault = issue;
              active.faultMessage = message;
            }
          }
          set({ issue: name === "NotFoundError" ? null : issue, lastError: message });
          trace("connection_failed", undefined, message);
        }
      } finally {
        port?.removeEventListener?.("disconnect", onDisconnect);
        globalThis.document?.removeEventListener("visibilitychange", onVisibility);
        if (active.timer) clearInterval(active.timer);
        if (active.writer) {
          try {
            await serialDeadline(active.writes, OPERATION_MS);
            if (active.fault) await serialDeadline(active.writer.abort(), OPERATION_MS);
          } catch (error) {
            trace(error instanceof LuminaBoxSerialTimeout ? "writer_cleanup_timeout" : "writer_cleanup_failed",
              undefined, error instanceof Error ? error.message : String(error));
          }
          finally { active.writer.releaseLock(); active.writer = null; }
        }
        if (opened && port) {
          const closing = port.close();
          try { await serialDeadline(closing, OPERATION_MS); closed = true; }
          catch (error) {
            if (error instanceof LuminaBoxSerialTimeout) {
              trace("close_timeout", undefined, "serial_cleanup_timeout");
              set({ status: "disconnecting", ...(!active.fault
                ? { issue: "operation_timeout" as const, lastError: "serial_cleanup_timeout" } : {}) });
              try { await closing; closed = true; }
              catch (closeError) { trace("close_failed", undefined, closeError instanceof Error ? closeError.message : String(closeError)); }
            } else {
              const message = error instanceof Error ? error.message : String(error);
              trace("close_failed", undefined, message);
              if (!active.fault) set({ issue: "connection_lost", lastError: message });
            }
          }
        }
        if (connection === active) {
          const retry = !active.cancelled && opened && closed && port && active.mode === "reliable"
            && (active.fault === "connection_lost" || active.fault === "operation_timeout"
              || get().issue === "connection_lost") && recoveryAttempts < 2;
          if (retry && port) {
            recoveryAttempts += 1;
            const authorizedPort = port;
            const next = makeConnection();
            next.wasReliable = true;
            connection = next;
            set({ status: "recovering", mode: "unknown" });
            trace("authorized_port_retry", undefined, String(recoveryAttempts));
            next.task = new Promise<void>((resolve, reject) => {
              setTimeout(() => {
                if (next.cancelled) { if (connection === next) { connection = null; set({ status: "disconnected", mode: "unknown" }); } resolve(); return; }
                void run(next, { requestPort: async () => authorizedPort }, receive).then(resolve, reject);
              }, 1000);
            });
          } else { connection = null; set({ status: "disconnected", mode: "unknown", panelFrame: null }); }
        }
      }
    };

    const connect = (receive?: Receiver, selectedPort?: LuminaBoxSerialPort) => {
      if (connection || (!options.panelOnly && !receive)) return;
      const api = selectedPort ? { requestPort: async () => selectedPort } : getApi();
      if (!api) { set({ issue: "unsupported" }); return; }
      recoveryAttempts = 0;
      const active = makeConnection();
      active.wasReliable = expectedDevice !== null;
      connection = active;
      set({ status: "connecting", mode: "unknown", issue: null, receivedBytes: 0, panelFrame: null,
        receivedCount: 0, lastMeasurement: null, lastHeartbeatAt: null, lastError: null });
      trace("connect_started");
      active.task = run(active, api, receive);
    };
    return {
      status: "disconnected", mode: "unknown", issue: null, captureId, pendingCount: 0,
      panelFrame: null,
      sendPanel: (payload) => {
        const active = connection;
        if (!active?.writer || active.cancelled || active.fault || get().status !== "connected") return false;
        if (active.mode !== "reliable" && active.mode !== "panel") return false;
        queueWrite(active, payload.type, undefined, async (writer) => {
          const msg = { protocol: "lumina-box-panel", version: 1, ...payload };
          if (active.mode === "panel") active.health.panelProbe();
          await serialDeadline(writer.write(new TextEncoder().encode(JSON.stringify(msg) + "\n")), OPERATION_MS);
        });
        return true;
      },
      receivedBytes: 0, receivedCount: 0, lastMeasurement: null, lastHeartbeatAt: null, lastError: null, trace: [],
      connect,
      connectPanel: (port) => { if (options.panelOnly) connect(undefined, port); },
      disconnect: async (issue) => {
        if (issue === "material_changed") { expectedDevice = null; rotate(); }
        const active = connection;
        if (!active) { set({ issue: issue ?? null, receivedCount: 0, lastMeasurement: null }); return; }
        active.cancelled = true;
        if (active.timer) clearInterval(active.timer);
        set({ status: "disconnecting", issue: issue ?? null, receivedCount: 0, lastMeasurement: null, panelFrame: null });
        void active.reader?.cancel().catch(() => undefined);
        try { await serialDeadline(active.task ?? Promise.resolve(), OPERATION_MS); }
        catch (error) {
          trace("disconnect_wait_failed", undefined, error instanceof Error ? error.message : String(error));
          set({ status: "disconnecting", ...(!active.fault && !get().issue ? {
            issue: error instanceof LuminaBoxSerialTimeout ? "operation_timeout" as const : "connection_lost" as const,
            lastError: error instanceof LuminaBoxSerialTimeout ? "serial_cleanup_timeout"
              : error instanceof Error ? error.message : String(error),
          } : {}) });
        }
      },
      resetCapture: () => {
        if (options.panelOnly) return;
        expectedDevice = null;
        rotate();
        const active = connection;
        if (active && !active.cancelled && active.writer && !active.fault) handshake(active);
      },
      replay: () => {
        const active = connection;
        if (active && !active.cancelled && active.mode === "reliable") command(active, "replay");
      },
    };
  });
  if (import.meta.hot) developmentStores.add(store);
  return store;
}

export const useLuminaBoxSerialStore = createLuminaBoxSerialStore();

if (import.meta.hot) {
  import.meta.hot.dispose(() => {
    for (const store of developmentStores) void store.getState().disconnect();
    developmentStores.clear();
  });
}
