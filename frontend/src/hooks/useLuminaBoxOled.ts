import { useEffect, useRef } from "react";
import type { BoxKey } from "../api/luminaBoxPanel";
import type { BoxPanelSerialStore } from "./useLuminaBoxPanelController";
import { applySimulatedButtonKey, createInitialLocalOledNavState, resolveFirmwareOledSnapshot } from "../utils/luminaBoxOledNavigation";
import { buildFirmwareRenderedPage, getFirmwareOledSignature } from "../utils/luminaBoxOledPage";
import { renderSimulatedOled } from "../utils/luminaBoxOledRenderer";

/** Both display surfaces consume the same hardware state, prediction and refresh timing. */
export function useLuminaBoxOled(store: BoxPanelSerialStore | undefined, visible: boolean,
  surface: () => HTMLCanvasElement | null, painted?: () => void) {
  const feedback = useRef<((key: BoxKey) => void) | null>(null);
  useEffect(() => {
    if (!visible) return;
    let nav = createInitialLocalOledNavState();
    let signature = "";
    let sampleId = "";
    let previousBoot: string | undefined;
    let sampledAt = 0;
    let lastPaint = -Infinity;
    let wake: ReturnType<typeof setTimeout> | undefined;
    const draw = () => {
      clearTimeout(wake);
      const canvas = surface();
      if (!canvas || document.hidden) return;
      const now = performance.now();
      const state = store?.getState();
      const frame = state?.panelFrame;
      const last = state?.lastMeasurement;
      const measurement = frame && last?.measurement_id.startsWith(frame.boot + "-") ? last : null;
      const snapshot = resolveFirmwareOledSnapshot(frame, measurement, nav, now);
      if (Date.now() - sampledAt >= 1800) snapshot.live = null;
      const page = buildFirmwareRenderedPage(snapshot);
      const next = getFirmwareOledSignature(page);
      if (next !== signature) {
        renderSimulatedOled(canvas, page);
        signature = next;
        painted?.();
      }
      lastPaint = now;
      const expiry = Math.min(nav.optimisticUntil > now ? nav.optimisticUntil - now + 1 : Infinity,
        snapshot.live ? Math.max(1, sampledAt + 1800 - Date.now()) : Infinity);
      if (Number.isFinite(expiry)) wake = setTimeout(draw, expiry);
    };
    const update = () => {
      const frame = store?.getState().panelFrame;
      if (previousBoot !== frame?.boot) nav = createInitialLocalOledNavState();
      previousBoot = frame?.boot;
      const id = frame?.live ? frame.boot + ":" + frame.live.seq : "";
      if (id !== sampleId) { sampleId = id; sampledAt = frame?.liveReceivedAt ?? frame?.receivedAt ?? 0; }
      if (frame && nav.baseRev !== null && (frame.rev !== nav.baseRev || frame.result === "stale" || frame.result === "busy")) {
        nav = { ...nav, loc: frame.loc, optimisticUntil: 0, baseRev: null };
      }
      const wait = 80 - (performance.now() - lastPaint);
      if (wait <= 0) draw();
      else { clearTimeout(wake); wake = setTimeout(draw, wait); }
    };
    feedback.current = key => {
      const frame = store?.getState().panelFrame;
      const now = performance.now();
      const snapshot = resolveFirmwareOledSnapshot(frame, null, nav, now);
      const lights = snapshot.live?.lights;
      nav = applySimulatedButtonKey({ ...nav, loc: snapshot.loc,
        l1On: snapshot.lightOverride?.l1 ?? (lights === "transmit" || lights === "mixed"),
        l2On: snapshot.lightOverride?.l2 ?? (lights === "reflect" || lights === "mixed") }, key, frame?.cal ?? 0, now, frame?.rev ?? null);
      draw();
    };
    update();
    const unsubscribe = store?.subscribe((next, previous) => {
      if (next.panelFrame !== previous.panelFrame || next.lastMeasurement !== previous.lastMeasurement) update();
    });
    return () => { clearTimeout(wake); unsubscribe?.(); feedback.current = null; };
  }, [store, visible, surface, painted]);
  return feedback;
}
