import { useLayoutEffect, useRef } from "react";

import { useI18n } from "../../i18n/context";
import {
  renderPrintSimulationToContext,
  SUPPORTED_PREVIEW_NOZZLE_SIZES_MM,
  type PrintResolutionEstimate,
  type PrintSimulationPlan,
} from "../../utils/printResolutionPreview";
import Button from "../ui/Button";
import CloseButton from "../ui/CloseButton";
import type { CanvasPreviewSurfaceViewport } from "../ui/CanvasPreviewSurface";
import { cx, StatusBanner } from "../ui/panelPrimitives";

export function formatNozzleLabel(mm: number): string {
  return Math.abs(mm * 10 - Math.round(mm * 10)) < 1e-6
    ? mm.toFixed(1)
    : mm.toFixed(2).replace(/0$/, "");
}

export function PrintSimulationOverlay({
  plan,
  active,
  simKey,
  viewport,
}: {
  plan: PrintSimulationPlan | null;
  active: boolean;
  simKey: string | null;
  viewport: CanvasPreviewSurfaceViewport;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useLayoutEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    if (!active || !plan) {
      if (canvas.width > 0 && canvas.height > 0) {
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.clearRect(0, 0, canvas.width, canvas.height);
      }
      return;
    }

    const dpr =
      typeof window !== "undefined" && window.devicePixelRatio > 0
        ? window.devicePixelRatio
        : 1;
    const bufW = Math.max(1, Math.round(viewport.containerSize.width * dpr));
    const bufH = Math.max(1, Math.round(viewport.containerSize.height * dpr));
    if (canvas.width !== bufW) canvas.width = bufW;
    if (canvas.height !== bufH) canvas.height = bufH;

    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, bufW, bufH);

    const rect = viewport.imageScreenRect;
    renderPrintSimulationToContext(ctx, plan, {
      destX: rect.x * dpr,
      destY: rect.y * dpr,
      destWidth: rect.width * dpr,
      destHeight: rect.height * dpr,
    });
  }, [active, plan, viewport]);

  return (
    <canvas
      ref={canvasRef}
      data-testid="print-resolution-preview-canvas"
      data-active={active ? "true" : undefined}
      data-sim-key={active ? (simKey ?? undefined) : undefined}
      data-render-mode="vector-bezier"
      aria-hidden="true"
      className={cx(
        "pointer-events-none absolute inset-0 z-[2] h-full w-full",
        !active && "hidden",
      )}
    />
  );
}

export function PrintSimulationToolbar({
  viewMode,
  activeNozzleMm,
  deviceNozzleMm,
  physicalReadoutText,
  onViewMode,
  onNozzleMm,
}: {
  viewMode: "design" | "print";
  activeNozzleMm: number;
  deviceNozzleMm: number;
  physicalReadoutText: string;
  onViewMode: (mode: "design" | "print") => void;
  onNozzleMm: (nozzleMm: number | null) => void;
}) {
  const { t } = useI18n();
  const nozzleCompareOptions = (() => {
    const set = new Set<number>(SUPPORTED_PREVIEW_NOZZLE_SIZES_MM);
    set.add(deviceNozzleMm);
    return Array.from(set).sort((a, b) => a - b);
  })();

  return (
    <div
      data-testid="color-preview-2d-toolbar"
      className="panel-divider flex shrink-0 flex-col gap-1 border-b bg-slate-50/95 px-2.5 py-1.5 dark:bg-slate-950/95"
    >
      <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
        <div
          role="group"
          aria-label={t("color_2d_view_mode_group")}
          className="inline-flex items-center gap-1"
        >
          <Button
            label={t("color_2d_view_design")}
            variant="ghost"
            size="sm"
            active={viewMode === "design"}
            data-testid="color-preview-2d-view-design"
            onClick={() => onViewMode("design")}
            className="selection-tool-control min-h-7 px-2.5 py-1 text-xs"
          />
          <Button
            label={t("color_2d_view_print_preview")}
            variant="ghost"
            size="sm"
            active={viewMode === "print"}
            data-testid="color-preview-2d-view-print"
            onClick={() => onViewMode("print")}
            className="selection-tool-control min-h-7 px-2.5 py-1 text-xs"
          />
        </div>

        <div
          role="group"
          aria-label={t("color_2d_nozzle_compare_group")}
          className="inline-flex items-center gap-1"
        >
          {nozzleCompareOptions.map((nozzleMm) => {
            const selected = Math.abs(activeNozzleMm - nozzleMm) < 1e-4;
            const label = `${formatNozzleLabel(nozzleMm)} mm`;
            return (
              <Button
                key={nozzleMm}
                label={label}
                variant="ghost"
                size="sm"
                active={selected}
                data-testid={`color-preview-2d-nozzle-${formatNozzleLabel(nozzleMm)}`}
                onClick={() => {
                  onNozzleMm(
                    Math.abs(nozzleMm - deviceNozzleMm) < 1e-4 ? null : nozzleMm,
                  );
                  if (viewMode !== "print") {
                    onViewMode("print");
                  }
                }}
                className="selection-tool-control min-h-7 px-2 py-1 text-[11px]"
              />
            );
          })}
        </div>
      </div>

      <p
        data-testid="color-preview-2d-physical-readout"
        className="min-w-0 truncate text-[11px] leading-4 text-slate-600 dark:text-slate-300"
        title={physicalReadoutText}
      >
        {physicalReadoutText}
      </p>
    </div>
  );
}

export function PrintSimulationSmallFormatBanner({
  estimate,
  copy,
  showVectorAction,
  vectorActionLabel,
  showFinerNozzle,
  onVectorAction,
  onTry02Nozzle,
  onDismiss,
}: {
  estimate: PrintResolutionEstimate;
  copy: string;
  showVectorAction: boolean;
  vectorActionLabel: string;
  showFinerNozzle: boolean;
  onVectorAction: () => void;
  onTry02Nozzle: () => void;
  onDismiss: () => void;
}) {
  const { t } = useI18n();
  return (
    <div className="panel-divider shrink-0 border-b bg-slate-50/90 px-2.5 py-1.5 dark:bg-slate-950/90">
      <StatusBanner
        tone="info"
        role="status"
        data-testid="color-preview-2d-small-format-banner"
        className="items-center py-1.5"
        action={
          <div className="flex items-center gap-1.5">
            {estimate.recommendation.should_recommend_vector && showVectorAction && (
              <button
                type="button"
                data-testid="color-preview-2d-recommend-vector-action"
                onClick={onVectorAction}
                className="action-control rounded-md px-2.5 py-1 text-xs font-medium"
              >
                {vectorActionLabel}
              </button>
            )}
            {showFinerNozzle && (
              <button
                type="button"
                data-testid="color-preview-2d-try-02-nozzle"
                onClick={onTry02Nozzle}
                className="action-control rounded-md px-2 py-1 text-xs font-medium"
              >
                {t("small_format_action_try_02_nozzle")}
              </button>
            )}
            <CloseButton
              label={t("small_format_action_dismiss")}
              onClick={onDismiss}
              data-testid="color-preview-2d-small-format-dismiss"
            />
          </div>
        }
      >
        <span className="text-xs leading-5">{copy}</span>
      </StatusBanner>
    </div>
  );
}
