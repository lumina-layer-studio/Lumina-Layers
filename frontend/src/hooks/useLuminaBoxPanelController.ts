import { useCallback, useEffect, useRef, useState } from "react";
import { nextPanelCommandId, type BoxKey, type PanelFrame } from "../api/luminaBoxPanel";
import type { useLuminaBoxSerialStore } from "../stores/luminaBoxSerialStore";

export type BoxPanelSerialStore = typeof useLuminaBoxSerialStore;

interface CoarsePanelSummary {
  fresh: boolean;
  controlsReady: boolean;
  stateKey: string;
  hasFrame: boolean;
  cal: number;
  liveSupported: boolean;
}

const MAX_QUEUED_KEYS = 2;

function deriveSummary(
  status: string,
  issue: string | null,
  rawFrame: (PanelFrame & { receivedAt: number }) | null,
  polling: boolean,
  since: number,
  now: number,
): CoarsePanelSummary {
  const connected = status === "connected";
  const fresh = !!rawFrame && connected && now - rawFrame.receivedAt < 1400;
  // Visual control readiness depends strictly on connection/frame/hardware-busy state,
  // never on single-click in-flight serial turnaround so clicking buttons causes 0 UI flicker.
  const controlsReady = polling && fresh && !rawFrame.busy;
  const stateKey = fresh
    ? rawFrame.busy ? "box_remote_busy" : "box_remote_live"
    : connected
      ? since > 0 && now - since > 2400 ? "box_remote_no_frame" : "box_remote_wait"
      : status === "disconnected"
        ? issue ? "box_remote_failed" : "box_remote_offline"
        : "box_remote_wait";
  return {
    fresh,
    controlsReady,
    stateKey,
    hasFrame: !!rawFrame,
    cal: rawFrame?.cal ?? 0,
    liveSupported: rawFrame?.live_supported === true,
  };
}

function sameSummary(a: CoarsePanelSummary, b: CoarsePanelSummary): boolean {
  return a.fresh === b.fresh
    && a.controlsReady === b.controlsReady
    && a.stateKey === b.stateKey
    && a.hasFrame === b.hasFrame
    && a.cal === b.cal
    && a.liveSupported === b.liveSupported;
}

/** Share one live screen and guarded key controller with the active USB owner. */
export function useLuminaBoxPanelController(
  store: BoxPanelSerialStore,
  enabled = true,
  locked = false,
  keysLocked = locked,
) {
  const status = store((state) => state.status);
  const issue = store((state) => state.issue);
  const connected = status === "connected";
  const polling = connected && enabled && !locked;

  const inFlight = useRef<{ boot?: string; id: number; at: number; key: boolean } | null>(null);
  const keyQueue = useRef<BoxKey[]>([]);
  const sinceRef = useRef(0);
  const enabledRef = useRef(enabled);
  const lockedRef = useRef(keysLocked);
  const pollingRef = useRef(polling);
  enabledRef.current = enabled;
  lockedRef.current = keysLocked;
  pollingRef.current = polling;

  const [notice, setNotice] = useState("");
  const [summary, setSummary] = useState<CoarsePanelSummary>(() => {
    const s = store.getState();
    return deriveSummary(s.status, s.issue, s.panelFrame, polling && !keysLocked, 0, Date.now());
  });

  const syncSummary = useCallback((now = Date.now()) => {
    const s = store.getState();
    const next = deriveSummary(
      s.status,
      s.issue,
      s.panelFrame,
      pollingRef.current && !lockedRef.current,
      sinceRef.current,
      now,
    );
    setSummary((prev) => (sameSummary(prev, next) ? prev : next));
  }, [store]);

  useEffect(() => {
    syncSummary();
  }, [status, issue, keysLocked, syncSummary]);

  useEffect(() => {
    const handleFrame = (frame: (PanelFrame & { receivedAt: number }) | null) => {
      const pending = inFlight.current;
      if (pending?.boot && pending.boot !== frame?.boot) {
        inFlight.current = null;
        keyQueue.current.length = 0;
        setNotice("box_remote_unconfirmed");
      }
      if (!frame || frame.busy || !pollingRef.current || lockedRef.current) {
        keyQueue.current.length = 0;
      }
      if (frame && enabledRef.current && frame.id === inFlight.current?.id) {
        const wasKey = inFlight.current.key;
        inFlight.current = null;
        if (wasKey) {
          const nextNotice = frame.result === "stale" ? "box_remote_stale" : frame.result === "busy" ? "box_remote_busy" : "";
          setNotice((prev) => (prev === nextNotice ? prev : nextNotice));
          if (frame.busy || frame.result === "busy" || frame.result !== "pressed" || !pollingRef.current || lockedRef.current) {
            keyQueue.current.length = 0;
          } else if (frame.result === "pressed" && keyQueue.current.length > 0) {
            const queuedKey = keyQueue.current.shift()!;
            const id = nextPanelCommandId();
            const sent = store.getState().sendPanel({
              type: "key",
              key: queuedKey,
              id,
              rev: frame.rev,
              boot: frame.boot,
            });
            if (sent) {
              inFlight.current = { id, at: Date.now(), key: true, boot: frame.boot };
            } else {
              keyQueue.current.length = 0;
            }
          }
        }
      }
      syncSummary();
    };
    handleFrame(store.getState().panelFrame);
    let lastSeen = store.getState().panelFrame;
    return store.subscribe((state) => {
      if (state.panelFrame !== lastSeen) {
        lastSeen = state.panelFrame;
        handleFrame(state.panelFrame);
      }
    });
  }, [store, syncSummary]);

  useEffect(() => {
    if (!polling) {
      inFlight.current = null;
      keyQueue.current.length = 0;
      sinceRef.current = 0;
      setNotice((prev) => (prev === "" ? prev : ""));
      syncSummary();
      return;
    }
    sinceRef.current = Date.now();
    const tick = () => {
      if (typeof document !== "undefined" && document.hidden) return;
      const now = Date.now();
      const pending = inFlight.current;
      if (pending && now - pending.at < 1000) {
        syncSummary(now);
        return;
      }
      if (pending?.key) {
        keyQueue.current.length = 0;
        setNotice((prev) => (prev === "box_remote_unconfirmed" ? prev : "box_remote_unconfirmed"));
      }
      const id = nextPanelCommandId();
      inFlight.current = store.getState().sendPanel({ type: "view", id }) ? { id, at: now, key: false } : null;
      syncSummary(now);
    };
    tick();
    document.addEventListener("visibilitychange", tick);
    const timer = window.setInterval(tick, 220);
    return () => {
      document.removeEventListener("visibilitychange", tick);
      window.clearInterval(timer);
      inFlight.current = null;
      keyQueue.current = [];
    };
  }, [polling, store, syncSummary]);

  const press = useCallback((key: BoxKey) => {
    const current = store.getState();
    const observed = current.panelFrame;
    const now = Date.now();
    if (!enabledRef.current || lockedRef.current || current.status !== "connected" || !observed || observed.busy
      || now - observed.receivedAt >= 1400) return false;
    if (inFlight.current?.key) {
      if (keyQueue.current.length >= MAX_QUEUED_KEYS) return false;
      keyQueue.current.push(key);
      return true;
    }
    const id = nextPanelCommandId();
    if (!current.sendPanel({ type: "key", key, id, rev: observed.rev, boot: observed.boot })) return false;
    inFlight.current = { id, at: now, key: true, boot: observed.boot };
    setNotice((prev) => (prev === "" ? prev : ""));
    return true;
  }, [store]);

  return { ...summary, status, notice, press };
}
