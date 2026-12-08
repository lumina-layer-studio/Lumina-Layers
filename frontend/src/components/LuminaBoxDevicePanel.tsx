import { memo, useEffect, useRef } from "react";
import { useI18n } from "../i18n/context";
import { drawBoxFrame, type BoxKey } from "../api/luminaBoxPanel";
import type { useLuminaBoxSerialStore } from "../stores/luminaBoxSerialStore";
import { useLuminaBoxPanelController } from "../hooks/useLuminaBoxPanelController";
import { wellClass } from "./ui/panelPrimitives";

type SerialStore = typeof useLuminaBoxSerialStore;

const BUTTONS: { key: BoxKey; glyph: string; shortcut: string }[] = [
  { key: "up", glyph: "↑", shortcut: "↑" },
  { key: "ok", glyph: "✓", shortcut: "Enter" },
  { key: "down", glyph: "↓", shortcut: "↓" },
  { key: "back", glyph: "↶", shortcut: "Esc" },
];

const KEYBOARD: Record<string, BoxKey> = {
  ArrowUp: "up",
  ArrowDown: "down",
  Enter: "ok",
  Escape: "back",
};

const CAL_ITEMS: { key: string; bit: number }[] = [
  { key: "box_virtual_cal_white", bit: 0 },
  { key: "box_virtual_cal_black", bit: 1 },
  { key: "box_virtual_cal_transmission", bit: 2 },
];

export type BoxRemote = Pick<ReturnType<typeof useLuminaBoxPanelController>, "fresh" | "controlsReady" | "stateKey" | "cal" | "notice" | "press">;
function RawScreen({ store, fresh }: { store: SerialStore; fresh: boolean }) {
  const { t } = useI18n();
  const canvas = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    let previous: string | undefined;
    const paint = () => {
      const pixels = store.getState().panelFrame?.pixels;
      if (pixels && previous !== pixels && canvas.current) drawBoxFrame(canvas.current, pixels);
      previous = pixels;
    };
    paint();
    return store.subscribe(paint);
  }, [store]);
  return <canvas width={128} height={64} ref={canvas} aria-label={t("box_remote_screen")} hidden={!fresh} className="h-full w-full [image-rendering:pixelated]" />;
}

export function ManualDevicePanel({ store }: { store: SerialStore }) {
  const remote = useLuminaBoxPanelController(store);
  return <LuminaBoxDevicePanel store={store} remote={remote} />;
}

const LuminaBoxDevicePanel = memo(function LuminaBoxDevicePanel({ store, remote }: { store: SerialStore; remote: BoxRemote }) {
  const { t } = useI18n();
  const { fresh: hasLiveScreen, controlsReady: effectiveCanPress, notice, press: handlePress, stateKey: state } = remote;
  return (
    <section
      tabIndex={0}
      aria-label={t("box_remote_title")}
      data-testid="lumina-box-device-panel"
      onKeyDown={(e) => {
        if ((e.target as HTMLElement).closest("button, input, select, textarea, [contenteditable]") || e.altKey || e.ctrlKey || e.metaKey) return;
        const key = KEYBOARD[e.key];
        if (!key) return;
        e.preventDefault();
        e.stopPropagation();
        if (!e.repeat) handlePress(key);
      }}
      className={`${wellClass} flex flex-col gap-3.5 p-4 outline-none focus-visible:ring-4 focus-visible:ring-[var(--focus-ring)]`}
    >
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span
            className={`h-2 w-2 rounded-full ${hasLiveScreen ? "bg-emerald-500" : "bg-slate-400 dark:bg-slate-500"}`}
            aria-hidden="true"
          />
          <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">{t("box_remote_title")}</h3>
          <span className="text-xs text-slate-500 dark:text-slate-400">{t(state)}</span>
        </div>

      </header>

      <div className="grid gap-3.5 sm:grid-cols-[minmax(160px,1.25fr)_minmax(160px,1fr)] sm:items-stretch">
        {/* Precision matte OLED bezel */}
        <div className="relative grid aspect-[2/1] w-full place-items-center overflow-hidden rounded-[10px] border-4 border-slate-800 bg-slate-950 dark:border-slate-700">
          <RawScreen store={store} fresh={hasLiveScreen} />
          {!hasLiveScreen && (
            <span className="text-xs text-slate-400">{t("box_remote_screen")}</span>
          )}
        </div>

        {/* Tactile 2x2 hardware keypad */}
        <div className="grid grid-cols-2 grid-rows-2 gap-2">
          {BUTTONS.map(({ key, glyph, shortcut }) => {
            const isPrimary = key === "ok";
            return (
              <button
                type="button"
                key={key}
                disabled={!effectiveCanPress}
                data-panel-key={key}
                onClick={() => handlePress(key)}
                aria-label={t("box_remote_" + key)}
                title={`${t("box_remote_" + key)} (${shortcut})`}
                className={`relative flex min-h-12 flex-col items-center justify-center rounded-[10px] px-2 py-1.5 transition-all focus-visible:outline-none focus-visible:ring-4 focus-visible:ring-[var(--focus-ring)] active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-45 ${
                  isPrimary
                    ? "bg-blue-600 text-white hover:bg-blue-700"
                    : "bg-[var(--surface-panel-strong)] text-slate-800 hover:bg-slate-200/70 dark:text-slate-100 dark:hover:bg-slate-800"
                }`}
              >
                <span className="text-base font-semibold leading-none" aria-hidden="true">{glyph}</span>
                <span className="mt-0.5 text-[11px] font-medium leading-tight">{t("box_remote_" + key)}</span>
                <kbd className={`absolute bottom-1 right-1.5 hidden text-[9px] sm:inline ${isPrimary ? "text-blue-100/80" : "text-slate-400 dark:text-slate-500"}`}>
                  {shortcut}
                </kbd>
              </button>
            );
          })}
        </div>
      </div>

      {/* Localized calibration pills */}
      {hasLiveScreen && (
        <div className="flex flex-wrap items-center gap-2 pt-0.5">
          {CAL_ITEMS.map(({ key, bit }) => {
            const saved = (remote.cal & (1 << bit)) !== 0;
            return (
              <span
                key={key}
                className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-medium ${
                  saved
                    ? "bg-emerald-500/12 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300"
                    : "bg-amber-500/12 text-amber-700 dark:bg-amber-500/15 dark:text-amber-300"
                }`}
              >
                <span className={`h-1.5 w-1.5 rounded-full ${saved ? "bg-emerald-500" : "bg-amber-500"}`} />
                <span>{t(key)}</span>
                <span className="opacity-75">· {t(saved ? "box_remote_saved" : "box_remote_empty")}</span>
              </span>
            );
          })}
        </div>
      )}

      <p className="text-xs leading-5 text-[var(--surface-text-muted)]">{t("box_hardware_calibration_retest_hint")}</p>

      {notice && (
        <p className="text-xs font-medium text-amber-700 dark:text-amber-300" role="status">
          {t(notice)}
        </p>
      )}
    </section>
  );
});

export default LuminaBoxDevicePanel;
