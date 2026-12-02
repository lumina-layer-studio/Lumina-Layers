import { boxGuideDelay } from "./luminaBoxGuided";
import { BoxStopDetector, boxGuideXYZStable, type BoxXYZ } from "./luminaBoxMotion";
import type { LuminaBoxMeasurement } from "./luminaBoxSerial";
import { useLuminaBoxGuidedSerialStore as store } from "../stores/luminaBoxGuidedSerialStore";

export type AlignmentPhase = "placing" | "moving" | "sampling" | "manual" | "confirm";
interface AlignmentOptions {
  reference?: BoxXYZ;
  automatic(): boolean;
  initialConfirmation: number;
  confirmed(): number;
  report(phase: AlignmentPhase, count: number): void;
  measure(): Promise<LuminaBoxMeasurement>;
}

/** Keep consuming each panel sample while the reader changes menus to obtain the formal measurement. */
export async function measureAlignedPatch(signal: AbortSignal, options: AlignmentOptions) {
  const expectedBoot = store.getState().panelFrame?.boot;
  const detector = new BoxStopDetector(options.reference);
  let confirmation = options.initialConfirmation;
  let manual = false;
  let receivedAt = 0;
  let measuring = false;
  let divergent = false;
  let plateau: BoxXYZ | undefined;
  let lastSeq: number | undefined;
  const ingest = () => {
    const frame = store.getState().panelFrame;
    const sample = frame?.live;
    if (!frame || frame.boot !== expectedBoot || !sample || sample.seq === lastSeq) return;
    if (measuring) {
      if (plateau && sample.ready && sample.reflectance_xyz && !boxGuideXYZStable([plateau, sample.reflectance_xyz])) divergent = true;
    } else {
      detector.automatic = options.automatic();
      if (!detector.push({ ...sample, boot: frame.boot, receivedAt: frame.liveReceivedAt ?? frame.receivedAt })) return;
    }
    lastSeq = sample.seq;
    receivedAt = frame.liveReceivedAt ?? frame.receivedAt;
  };
  const checkConnection = () => {
    signal.throwIfAborted();
    const state = store.getState();
    if (state.status !== "connected") throw new Error("box_guide_disconnected");
    if (!state.panelFrame || state.panelFrame.boot !== expectedBoot) throw new Error("box_guide_restarted");
    return state.panelFrame;
  };
  const unsubscribe = store.subscribe(ingest);
  try {
    ingest();
    while (!signal.aborted) {
      const frame = checkConnection();
      if (options.confirmed() !== confirmation) {
        confirmation = options.confirmed();
        detector.confirmPosition();
        manual = true;
      }
      if (!frame.live_supported) {
        options.report("manual", 0);
        if (manual) break;
      } else {
        const { state, count, values } = detector.state;
        const fresh = Date.now() - receivedAt < 1500;
        if (fresh && state === "ready") { plateau = values; break; }
        const phase = !fresh || state === "waiting" ? options.reference ? "moving" : "placing"
          : state === "ambiguous" ? options.automatic() ? "confirm" : "manual" : "sampling";
        options.report(phase, fresh ? count : 0);
      }
      await boxGuideDelay(100, signal);
    }
    checkConnection();
    measuring = true;
    options.report("sampling", plateau ? 5 : 0);
    const reading = await options.measure();
    checkConnection();
    if (!divergent && (!plateau || reading.mode === "reflect" && boxGuideXYZStable([plateau, reading.reflectance_xyz]))) return reading;
    return null;
  } finally { unsubscribe(); }
}
