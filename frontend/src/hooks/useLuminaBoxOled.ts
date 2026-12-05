import { useEffect } from "react";
import type { BoxPanelSerialStore } from "./useLuminaBoxPanelController";
import { buildOledStatusSnapshot, getOledStatusSignature, renderSimulatedOled } from "../utils/luminaBoxOledRenderer";

const LIVE_STALE_MS = 1800;
const PAINT_INTERVAL_MS = 80;

/** Paint the HiDPI status & live readout OLED screen whenever device telemetry changes. */
export function useLuminaBoxOled(
  store: BoxPanelSerialStore | undefined,
  visible: boolean,
  surface: () => HTMLCanvasElement | null,
  painted?: () => void,
) {
  useEffect(() => {
    if (!visible) return;
    let signature = "";
    let sampleId = "";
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
      const liveFresh = !!frame?.live && Date.now() - sampledAt < LIVE_STALE_MS;
      const snapshot = buildOledStatusSnapshot(frame, state?.lastMeasurement, liveFresh);
      const next = getOledStatusSignature(snapshot);
      if (next !== signature) {
        renderSimulatedOled(canvas, snapshot);
        signature = next;
        painted?.();
      }
      lastPaint = now;
      if (liveFresh) {
        wake = setTimeout(draw, Math.max(1, sampledAt + LIVE_STALE_MS - Date.now()));
      }
    };

    const update = () => {
      const frame = store?.getState().panelFrame;
      const id = frame?.live ? `${frame.boot}:${frame.live.seq}` : "";
      if (id !== sampleId) {
        sampleId = id;
        sampledAt = frame?.liveReceivedAt ?? frame?.receivedAt ?? 0;
      }
      const wait = PAINT_INTERVAL_MS - (performance.now() - lastPaint);
      if (wait <= 0) draw();
      else {
        clearTimeout(wake);
        wake = setTimeout(draw, wait);
      }
    };

    update();
    const unsubscribe = store?.subscribe((next, previous) => {
      if (next.panelFrame !== previous.panelFrame || next.lastMeasurement !== previous.lastMeasurement) update();
    });
    return () => {
      clearTimeout(wake);
      unsubscribe?.();
    };
  }, [store, visible, surface, painted]);
}
