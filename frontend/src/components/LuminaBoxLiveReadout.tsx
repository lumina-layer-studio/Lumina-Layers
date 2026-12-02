import { memo, useEffect, useRef, useState } from "react";
import type { BoxLiveObservation } from "../api/luminaBoxMotion";
import { useLuminaBoxGuidedSerialStore } from "../stores/luminaBoxGuidedSerialStore";
import { useI18n } from "../i18n/context";
import { wellClass } from "./ui/panelPrimitives";

interface LiveReadoutProps {
  calibrated: boolean;
  supported: boolean;
  hasFrame?: boolean;
  usbBusy: boolean;
  busy: boolean;
  serialConnected: boolean;
  onResumeLive: () => void;
}

const THROTTLE_MS = 180;

function xyzPercentToSrgb(xyz: readonly [number, number, number]): string {
  const x = Math.max(0, xyz[0]) / 100;
  const y = Math.max(0, xyz[1]) / 100;
  const z = Math.max(0, xyz[2]) / 100;
  const lin = [
    3.2406 * x - 1.5372 * y - 0.4986 * z,
    -0.9689 * x + 1.8758 * y + 0.0415 * z,
    0.0557 * x - 0.2040 * y + 1.0570 * z,
  ];
  const rgb = lin.map((c) => {
    const clamped = Math.max(0, Math.min(1, c));
    const gamma = clamped <= 0.0031308 ? 12.92 * clamped : 1.055 * Math.pow(clamped, 1 / 2.4) - 0.055;
    return Math.round(Math.max(0, Math.min(1, gamma)) * 255);
  });
  return `rgb(${rgb[0]}, ${rgb[1]}, ${rgb[2]})`;
}

/** Isolated leaf component for live XYZ telemetry.
 * Subscribes imperatively to the guided serial store and throttles visual
 * repaints to ~180 ms so high-frequency live XYZ frames never re-render the
 * workspace, 3D scene, or progress tracks. */
const LuminaBoxLiveReadout = memo(function LuminaBoxLiveReadout({
  calibrated,
  supported,
  hasFrame = true,
  usbBusy,
  busy,
  serialConnected,
  onResumeLive,
}: LiveReadoutProps) {
  const { t, lang } = useI18n();
  const [sample, setSample] = useState<BoxLiveObservation | null>(() => {
    const f = useLuminaBoxGuidedSerialStore.getState().panelFrame;
    return f?.live ? { ...f.live, boot: f.boot, receivedAt: f.liveReceivedAt ?? f.receivedAt } : null;
  });

  const lastMeasurement = useLuminaBoxGuidedSerialStore(state => state.lastMeasurement);
  const boot = useLuminaBoxGuidedSerialStore(state => state.panelFrame?.boot);
  const latestRef = useRef<BoxLiveObservation | null>(sample);
  const lastPaintRef = useRef(0);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    let expiry: ReturnType<typeof setTimeout>;
    const schedulePaint = (next: BoxLiveObservation) => {
      clearTimeout(expiry);
      expiry = setTimeout(() => {
        latestRef.current = null;
        setSample(null);
      }, Math.max(0, next.receivedAt + 1800 - Date.now()));
      const changedBoot = latestRef.current?.boot !== next.boot;
      latestRef.current = next;
      const now = Date.now();
      const elapsed = now - lastPaintRef.current;
      if (changedBoot || elapsed >= THROTTLE_MS) {
        if (timerRef.current) {
          clearTimeout(timerRef.current);
          timerRef.current = null;
        }
        lastPaintRef.current = now;
        setSample(next);
        return;
      }
      if (!timerRef.current) {
        timerRef.current = setTimeout(() => {
          timerRef.current = null;
          lastPaintRef.current = Date.now();
          setSample(latestRef.current);
        }, THROTTLE_MS - elapsed);
      }
    };

    const initial = useLuminaBoxGuidedSerialStore.getState().panelFrame;
    if (initial?.live) {
      schedulePaint({ ...initial.live, boot: initial.boot, receivedAt: initial.liveReceivedAt ?? initial.receivedAt });
    }

    let lastKey = initial?.live ? `${initial.boot}:${initial.live.seq}` : "";
    const unsubscribe = useLuminaBoxGuidedSerialStore.subscribe((state) => {
      const f = state.panelFrame;
      if (!f?.live) {
        if (lastKey) { clearTimeout(expiry); latestRef.current = null; setSample(null); lastKey = ""; }
        return;
      }
      const key = `${f.boot}:${f.live.seq}`;
      if (key === lastKey) return;
      lastKey = key;
      schedulePaint({ ...f.live, boot: f.boot, receivedAt: f.liveReceivedAt ?? f.receivedAt });
    });

    return () => {
      clearTimeout(expiry);
      unsubscribe();
      if (timerRef.current) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, []);

  const measurement = serialConnected && boot && lastMeasurement?.measurement_id.startsWith(boot + "-") ? lastMeasurement : null;
  const liveFresh = !!sample && sample.boot === boot && Date.now() - sample.receivedAt < 1800 && serialConnected;
  const rawLive = liveFresh && !sample.reflectance_xyz;
  const transmission = !liveFresh && measurement?.mode === "transmit";
  const values = liveFresh
    ? (sample.reflectance_xyz ?? sample.xyz)
    : measurement
      ? (measurement.mode === "transmit" ? measurement.transmittance_xyz : measurement.reflectance_xyz)
      : null;

  const readoutState = usbBusy && busy
    ? "measuring"
    : !serialConnected || !hasFrame
      ? "waiting"
      : !supported
        ? "compatibility"
        : liveFresh
          ? sample.ready
            ? "live"
            : !calibrated
              ? "uncalibrated"
              : sample.lights === "reflect"
                ? "warming"
                : "manual"
          : "waiting";

  const timestamp = liveFresh ? new Date(sample.receivedAt).toLocaleTimeString(lang === "zh" ? "zh-CN" : "en-US")
    : t(measurement ? "box_live_last_formal" : "box_guide_wait_reading");

  const swatchColor = values && !rawLive && !transmission ? xyzPercentToSrgb(values) : null;

  return (
    <div
      className={`${wellClass} flex flex-col gap-2 px-3 py-2.5 sm:flex-row sm:items-center sm:justify-between sm:gap-3`}
      data-testid="lumina-box-live-readout"
    >
      {/* Left: Live swatch + label + concise status */}
      <div className="flex min-w-0 items-center gap-2.5">
        <span
          aria-hidden="true"
          className={`h-7 w-7 shrink-0 rounded-lg border border-slate-300/70 dark:border-slate-600/70 ${
            swatchColor ? "" : "bg-slate-200/80 dark:bg-slate-800/80"
          }`}
          style={swatchColor ? { backgroundColor: swatchColor } : undefined}
        />
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span className="truncate text-xs font-semibold text-slate-800 dark:text-slate-100">
              {t(transmission ? "box_virtual_usb_transmission" : rawLive ? "box_live_raw_readings" : "box_live_readings")}
            </span>
            <span className="shrink-0 text-[11px] tabular-nums text-slate-500 dark:text-slate-400">
              {timestamp}
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-x-2 text-[11px] text-slate-500 dark:text-slate-400" role="status">
            <span className="truncate">{t("box_live_status_" + readoutState)}</span>
            {supported && !busy && ["waiting", "manual"].includes(readoutState) && (
              <button
                type="button"
                onClick={onResumeLive}
                className="shrink-0 font-medium text-blue-600 transition-colors hover:text-blue-700 focus-visible:outline-none focus-visible:underline dark:text-blue-400 dark:hover:text-blue-300"
              >
                {t("box_live_resume")}
              </button>
            )}
          </div>
        </div>
      </div>

      {/* Right: Compact tabular XYZ readout pills */}
      <div className="grid shrink-0 grid-cols-3 gap-1.5 sm:w-[15.5rem]">
        {(["X", "Y", "Z"] as const).map((axis, index) => (
          <div key={axis} className="rounded-lg bg-[var(--surface-panel-strong)]/80 px-2 py-1 text-center">
            <span className="block text-[9px] font-semibold leading-none text-slate-500 dark:text-slate-400">{axis}</span>
            <span className="mt-0.5 block font-mono text-xs font-semibold leading-tight tracking-tight tabular-nums text-slate-900 dark:text-slate-100">
              {values ? values[index].toFixed(2) : "—"}
              {values && !(liveFresh && !sample?.reflectance_xyz) && (
                <span className="ml-0.5 text-[10px] font-normal text-slate-500 dark:text-slate-400">%</span>
              )}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
});

export default LuminaBoxLiveReadout;
