import { useCallback, useEffect } from "react";
import { SparklesIcon } from "@heroicons/react/24/outline";
import { useI18n } from "../i18n/context";
import { boxGuideCardKey, type BoxGuideStep } from "../api/luminaBoxGuidePlan";
import { cardName, interpolate, type CardTrackData } from "../utils/luminaBoxGuideProgress";
import type { useLuminaBoxGuided } from "../hooks/useLuminaBoxGuided";
import type { BoxMaterialSetup } from "../hooks/useLuminaBoxMaterialSetup";
import LuminaBoxMaterialSetup from "./LuminaBoxMaterialSetup";
import Button from "./ui/Button";
import { cardClass, StatusBanner } from "./ui/panelPrimitives";

interface Props {
  guide: ReturnType<typeof useLuminaBoxGuided>; setup: BoxMaterialSetup;
  ready: boolean; supported: boolean; blockedReason: string; autoModeReason: string; notice: string;
  fitViewport: boolean; cardTracks: CardTrackData[]; total: number; completed: number; previousPatch: number;
}
export default function GuideCaptureTask({ guide, setup, ready, supported, blockedReason, autoModeReason, notice,
  fitViewport, cardTracks, total, completed, previousPatch }: Props) {
  const { t } = useI18n();
  const { session, step, phase, pause, resume, reset, startCreatedDataset, confirmPosition } = guide;
  const warning = guide.reflectanceWarning;
  const brightWhite = warning?.code === "box_bare_white_above_reference";
  const active = !!session || guide.busy || phase === "done";
  const handleSetupStart = useCallback(() => {
    void startCreatedDataset(setup.create);
  }, [setup.create, startCreatedDataset]);

  const handleNextMaterial = useCallback(() => {
    reset();
    setup.nextMaterial();
  }, [reset, setup]);

  const describe = useCallback((key: string, targetStep?: BoxGuideStep, distance = 20) => interpolate(t(key), {
    name: targetStep?.name ?? "",
    number: (targetStep?.patchIndex ?? 0) + 1,
    thickness: (targetStep?.thickness ?? 0).toFixed(2),
    distance,
    backing: t(targetStep?.target.backing === "W" ? "lumina_box_material_white_backing" : "lumina_box_material_black_backing"),
    position: targetStep && targetStep.patchIndex > 0
      ? interpolate(t("box_guide_later_position"), { distance })
      : t("box_guide_first_position"),
  }), [t]);

  const cardIndex = step ? cardTracks.findIndex(item => item.cardKey === boxGuideCardKey(step)) : -1;
  const captureComplete = !!session && session.index >= session.steps.length;
  const previous = session && session.index > 0 ? session.steps[session.index - 1] : undefined;
  const changingCard = !!step && !!previous && boxGuideCardKey(previous) !== boxGuideCardKey(step);
  const distance = step ? Math.max(0, step.patchIndex - previousPatch) * 20 : 20;

  const instruction = captureComplete && phase !== "generating"
    ? t("box_guide_finished_pending")
    : phase === "placing"
      ? describe(step?.target.sample_role === "bare_backing" ? "box_guide_place_bare" : "box_guide_place", step, Math.max(0, step?.patchIndex ?? 0) * 20)
      : phase === "moving"
        ? describe("box_guide_move", step, distance)
        : t("box_guide_phase_" + phase);

  const restoring = !!session && !guide.busy;
  const canConfirm = guide.acceptingConfirmation && guide.busy && !guide.usbBusy && !guide.manualRequested
    && ["placing", "moving", "sampling", "confirm", "manual"].includes(phase);
  const needsManualAttention = phase === "confirm" || phase === "manual";

  useEffect(() => {
    const keydown = (event: KeyboardEvent) => {
      if (event.code !== "Space" || event.defaultPrevented || event.repeat || event.altKey || event.ctrlKey || event.metaKey
        || (event.target instanceof Element && event.target.closest("input,select,textarea,button,a[href],summary,[contenteditable],[role=button],[role=tab],[role=slider],[role=combobox],[role=checkbox],[role=switch]"))) return;
      const action = (needsManualAttention || guide.captureMode === "manual") && canConfirm ? confirmPosition : guide.busy ? pause
        : session && (ready || captureComplete) ? resume : null;
      if (action) { event.preventDefault(); action(); }
    };
    window.addEventListener("keydown", keydown);
    return () => window.removeEventListener("keydown", keydown);
  }, [needsManualAttention, guide.captureMode, canConfirm, confirmPosition, guide.busy, pause, session, ready, captureComplete, resume]);

  const stabilityCount = Math.min(guide.sampleCount, 5);

  return (
    <div
      className={`${cardClass} flex min-w-0 shrink-0 flex-col gap-2.5 p-4 ${fitViewport ? "[@media(min-width:1024px)_and_(min-height:700px)]:max-h-[calc(100%-7rem)] [@media(min-width:1024px)_and_(min-height:700px)]:overflow-y-auto [&>*]:shrink-0" : ""}`}
      aria-live="polite"
    >
      {warning && (
        <StatusBanner tone={brightWhite ? "warning" : "error"} role="alert" title={t(warning.code)}>
          <p className="text-xs font-medium tabular-nums">
            {warning.reflectance_percent_xyz.map((value, index) => `${"XYZ"[index]} ${value.toFixed(2)}%`).join(" · ")}
          </p>
          {brightWhite && <p className="text-xs leading-5">{t("box_bare_white_above_reference_detail")}</p>}
          <ol className="list-decimal space-y-0.5 ps-4 text-xs leading-5">
            <li>{t("box_reflectance_check_face")}</li>
            <li>{t("box_reflectance_check_diffuser")}</li>
            <li>{t(brightWhite ? "box_bare_white_calibration_option" : "box_reflectance_check_recalibrate")}</li>
          </ol>
          {!brightWhite && <p className="text-xs leading-5">{t("box_reflectance_blocked")}</p>}
          {guide.canConfirmReflectance && (
            <Button variant="secondary" tone={brightWhite ? "default" : "danger"}
              label={t(brightWhite ? "box_bare_white_confirm" : "box_reflectance_confirm_anomaly")}
              onClick={guide.confirmReflectance} />
          )}
        </StatusBanner>
      )}

      <div className="flex flex-col gap-1.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div
            className="inline-flex rounded-[10px] bg-[var(--surface-well)] p-1"
            role="group"
            aria-label={t("box_live_capture_mode")}
          >
            {(["auto", "manual"] as const).map((value) => {
              const pressed = (supported || restoring ? guide.captureMode : "manual") === value;
              const disabled = guide.usbBusy || (value === "auto" && !supported && !restoring);
              return (
                <button
                  key={value}
                  type="button"
                  aria-pressed={pressed}
                  disabled={disabled}
                  title={disabled && value === "auto" && autoModeReason ? t(autoModeReason) : undefined}
                  onClick={() => guide.setCaptureMode(value)}
                  className={`min-h-8 rounded-lg px-3 py-1 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-4 focus-visible:ring-[var(--focus-ring)] disabled:cursor-not-allowed disabled:opacity-45 ${
                    pressed
                      ? "bg-[var(--surface-panel-strong)] text-blue-700 dark:text-blue-300"
                      : "text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-200"
                  }`}
                >
                  {t("box_live_mode_" + value)}
                </button>
              );
            })}
          </div>

          {session && (
            <span className="text-[11px] text-slate-400 dark:text-slate-500">
              {t("box_guide_space_hint")}
            </span>
          )}
        </div>

        {autoModeReason && !restoring && (
          <p
            className="text-[11px] leading-relaxed text-slate-500 dark:text-slate-400"
            data-testid="box-live-mode-hint"
          >
            {t(autoModeReason)}
          </p>
        )}
      </div>

      {!active ? (
        <>
          <LuminaBoxMaterialSetup
            setup={setup}
            ready={ready}
            blockedReason={blockedReason}
            onStart={handleSetupStart}
          />
          {blockedReason.startsWith("box_setup_calibrate_") && (
            <p className="text-xs leading-5 text-[var(--surface-text-muted)]">{t("box_hardware_calibration_retest_hint")}</p>
          )}
        </>
      ) : (
        <div className="flex flex-col gap-3.5">

          {session && step && !captureComplete && (
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="rounded-md bg-[var(--surface-well)] px-2.5 py-1 font-medium text-slate-700 dark:text-slate-200">
                {interpolate(t("box_guide_card_number"), { number: cardIndex + 1, total: cardTracks.length })} · {cardName(step, t)}
              </span>
              <span className="rounded-md bg-blue-500/12 px-2.5 py-1 font-semibold tabular-nums text-blue-700 dark:bg-blue-500/18 dark:text-blue-300">
                {step.target.sample_role === "bare_backing"
                  ? t("box_guide_bare")
                  : interpolate(t("box_guide_patch"), { number: step.patchIndex + 1, slots: cardTracks[cardIndex]?.totalCount ?? 1, thickness: step.thickness.toFixed(2) })}
              </span>
            </div>
          )}

          {changingCard && previous && step && !captureComplete && (
            <StatusBanner
              tone="success"
              role="status"
              title={interpolate(t("box_guide_card_saved"), { card: cardName(previous, t), slots: cardTracks.find(item => item.cardKey === boxGuideCardKey(previous))?.totalCount ?? 1 })}
              data-testid="box-guide-card-switch-banner"
            >
              <p className="text-xs leading-5">
                {interpolate(t("box_guide_card_next"), { card: cardName(step, t), count: completed, total })}
              </p>
            </StatusBanner>
          )}

          <div className="space-y-1.5">
            <h3 className="text-xl font-semibold leading-snug tracking-tight text-slate-900 dark:text-slate-50">
              {instruction}
            </h3>
            {phase === "sampling" ? (
              <div className="flex flex-col gap-2 pt-1">
                <div className="flex items-center justify-between text-xs font-medium text-blue-600 dark:text-blue-400">
                  <span className="flex items-center gap-2">
                    <span className="h-2 w-2 animate-pulse rounded-full bg-blue-500" />
                    {t(guide.usbBusy ? "box_live_formal_measurement" : "box_live_stabilizing")}
                  </span>
                  <span className="font-mono tabular-nums">{stabilityCount}/5</span>
                </div>
                <div className="grid grid-cols-5 gap-1.5">
                  {[1, 2, 3, 4, 5].map((slot) => (
                    <div
                      key={slot}
                      className={`h-1.5 rounded-full transition-colors duration-200 ${
                        slot <= stabilityCount ? "bg-blue-600 dark:bg-blue-400" : "bg-slate-200 dark:bg-slate-700"
                      }`}
                    />
                  ))}
                </div>
              </div>
            ) : (
              <p className="text-sm leading-relaxed text-slate-600 dark:text-slate-300">
                {t(
                  phase === "done"
                    ? "box_guide_outcome_" + guide.outcome
                    : captureComplete
                      ? "box_guide_retry_generation_detail"
                      : session
                        ? "box_guide_orientation"
                        : "box_virtual_manual_hint",
                )}
              </p>
            )}
          </div>

          {session && !captureComplete && (
            <p className="text-xs leading-relaxed text-slate-500 dark:text-slate-400">
              {t("box_guide_position_note")}
            </p>
          )}

          {phase === "done" && (
            <StatusBanner tone="success" data-testid="box-guide-complete-banner">
              <span className="inline-flex items-center gap-1.5 text-sm font-medium">
                <SparklesIcon className="h-4 w-4" />
                {t("box_guide_done")}
              </span>
            </StatusBanner>
          )}

          <div className="flex flex-wrap items-center gap-2.5 pt-1">
            {guide.busy ? (
              <>
                <Button
                  label={t("box_guide_pause")}
                  onClick={pause}
                  className="min-w-[8.5rem]"
                />
                <Button
                  variant={needsManualAttention ? "primary" : "secondary"}
                  label={t(guide.manualRequested ? "box_live_manual_pending" : "box_live_capture_here")}
                  disabled={!canConfirm}
                  onClick={confirmPosition}
                />
              </>
            ) : session ? (
              <>
                <Button
                  label={t(captureComplete ? "box_guide_retry_generation" : warning ? "box_reflectance_remeasure" : "box_guide_resume")}
                  disabled={!ready && !captureComplete}
                  onClick={resume}
                  className="min-w-[9.5rem]"
                />
                <Button
                  variant="secondary"
                  label={t("box_guide_end_session")}
                  onClick={reset}
                />
              </>
            ) : (
              <Button
                label={t("box_setup_next")}
                onClick={handleNextMaterial}
                className="min-w-[9.5rem]"
              />
            )}
          </div>
        </div>
      )}

      {guide.error && (
        <StatusBanner tone="error" role="alert" className="box-capture-notice">
          <span className="text-xs leading-5">{t(guide.error)}</span>
        </StatusBanner>
      )}
      {notice && (
        <StatusBanner tone="warning" role="status" className="box-capture-notice">
          <span className="text-xs leading-5">{t(notice)}</span>
        </StatusBanner>
      )}
    </div>
  );
}
