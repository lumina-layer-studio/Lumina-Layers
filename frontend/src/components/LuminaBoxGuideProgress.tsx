import { memo } from "react";
import { CheckIcon } from "@heroicons/react/24/outline";
import { useI18n } from "../i18n/context";
import { interpolate, type CardTrackData } from "../utils/luminaBoxGuideProgress";
import { cardClass, wellClass } from "./ui/panelPrimitives";

export default memo(function DualCardProgress({
  datasetName,
  completed,
  total,
  tracks,
  preview = false,
}: {
  datasetName: string;
  completed: number;
  total: number;
  tracks: CardTrackData[];
  preview?: boolean;
}) {
  const { t } = useI18n();
  const pct = total > 0 ? Math.min(100, Math.round((completed / total) * 100)) : 0;

  return (
    <div
      className={`${cardClass} flex flex-col gap-2.5 p-3.5`}
      data-testid="box-guide-card-progress"
      data-preview={preview ? "true" : "false"}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate text-sm font-semibold text-slate-900 dark:text-slate-100">{datasetName}</span>
          {preview && (
            <span className="shrink-0 rounded-md bg-[var(--surface-well)] px-2 py-0.5 text-[11px] font-medium text-slate-500 dark:text-slate-400">
              {t("box_guide_plan_preview")}
            </span>
          )}
        </div>
        <span className="text-xs font-medium tabular-nums text-slate-600 dark:text-slate-300">
          {preview
            ? interpolate(t("box_guide_plan_ready"), { total })
            : interpolate(t("box_guide_progress"), { count: completed, total })}
        </span>
      </div>

      {!preview && (
        <div
          className="h-1.5 w-full overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800"
          role="progressbar"
          aria-label={t("box_guide_progress_label")}
          aria-valuenow={completed}
          aria-valuemin={0}
          aria-valuemax={Math.max(1, total)}
        >
          <div
            className={`h-full rounded-full transition-[width] duration-300 ease-out ${
              completed >= total && total > 0 ? "bg-emerald-500" : "bg-blue-600 dark:bg-blue-500"
            }`}
            style={{ width: `${pct}%` }}
          />
        </div>
      )}

      <div className="grid gap-2">
        {tracks.map((track) => (
          <div
            key={track.cardKey}
            data-complete={track.isComplete}
            className={`${wellClass} flex flex-col gap-1.5 px-3 py-2 transition-colors ${
              track.isCurrentCard ? "ring-1 ring-blue-500/40" : ""
            }`}
          >
            <div
              className={`flex items-center justify-between gap-2 text-xs font-medium ${
                track.isComplete
                  ? "text-emerald-700 dark:text-emerald-300"
                  : track.isCurrentCard
                    ? "text-blue-700 dark:text-blue-300"
                    : "text-slate-600 dark:text-slate-400"
              }`}
            >
              <span className="flex min-w-0 items-center gap-2 truncate">
                {track.isComplete && <CheckIcon className="h-3.5 w-3.5 shrink-0" />}
                <span className="truncate">{track.title}</span>
              </span>
              <small className="shrink-0 font-mono text-[11px] tabular-nums">
                {track.savedCount}/{track.totalCount}
              </small>
            </div>

            <div className={`grid gap-1.5 ${track.isBare ? "grid-cols-1" : "grid-cols-7"}`}>
              {track.slots.map((slot) => (
                <div
                  key={slot.patchIndex}
                  className={`relative flex flex-col items-center justify-center rounded-md px-1.5 py-1.5 text-center transition-colors ${
                    slot.current
                      ? "bg-blue-600 text-white"
                      : slot.saved
                        ? "bg-emerald-500/14 text-emerald-700 dark:bg-emerald-500/18 dark:text-emerald-300"
                        : "bg-[var(--surface-panel-strong)]/65 text-slate-500 dark:text-slate-400"
                  }`}
                >
                  <span className="font-mono text-[11px] font-semibold leading-none tabular-nums">
                    {slot.thicknessLabel}
                  </span>
                  <span className={`mt-1 font-mono text-[9px] leading-none ${slot.current ? "text-blue-100" : "opacity-70"}`}>
                    {t("box_guide_mm")}
                  </span>
                  {slot.saved && !slot.current && <CheckIcon className="pointer-events-none absolute right-1 top-1 h-2.5 w-2.5 opacity-80" />}
                </div>
              ))}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
});
