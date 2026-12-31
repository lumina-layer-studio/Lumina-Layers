import { useEffect, useMemo, useState } from "react";
import { useStore } from "zustand";
import { useI18n } from "../i18n/context";
import { getProjectWorkspace } from "../plate/workspace";
import {
  buildFlatPlateZBoundariesUm,
  parsePlateZBoundariesText,
  resolvePlateZFace,
  validateFlatPlateZBoundaries,
} from "../plate/plateZPlan";
import { useConverterStore } from "../stores/converter";
import { resolveMaterialPrintLayerCount } from "../stores/converter/sources";

const BACKING_STEP_OPTIONS = [0.12, 0.16, 0.2, 0.24] as const;

export default function PlateZPlanSection() {
  const { t } = useI18n();
  const workspace = getProjectWorkspace();
  const plate = useStore(workspace.project, (s) => s.document.plate);
  const busy = useStore(workspace.ui, (s) => s.busy);

  const colorMode = useConverterStore((s) => s.color_mode);
  const structureMode = useConverterStore((s) => s.structure_mode);
  const spacerThick = useConverterStore((s) => s.spacer_thick);
  const sourceVersion = useConverterStore((s) => s.source_version);
  const colorLayers = useConverterStore((s) => s.color_layers);
  const layerHeightMm = useConverterStore((s) => s.layer_height_mm);
  const materialLayerCount = useConverterStore((s) => s.materialLayerCount);
  const materialDynamicLayerCountEnabled = useConverterStore(
    (s) => s.materialDynamicLayerCountEnabled,
  );
  const materialMaxLayerCount = useConverterStore((s) => s.materialMaxLayerCount);
  const materialLayerHeightMm = useConverterStore((s) => s.materialLayerHeightMm);
  const selectedLutInfo = useConverterStore((s) => s.selectedLutInfo);

  const effectiveOpticalLayers = useMemo(() => {
    if (sourceVersion === "material") {
      return Math.max(
        1,
        resolveMaterialPrintLayerCount({
          source_version: sourceVersion,
          materialLayerCount,
          materialDynamicLayerCountEnabled,
          materialMaxLayerCount,
        }) || 5,
      );
    }
    return Math.max(1, colorLayers ?? selectedLutInfo?.max_color_layers ?? 5);
  }, [
    colorLayers,
    materialDynamicLayerCountEnabled,
    materialLayerCount,
    materialMaxLayerCount,
    selectedLutInfo?.max_color_layers,
    sourceVersion,
  ]);

  const effectiveOpticalHeightMm = useMemo(() => {
    if (sourceVersion === "material") {
      return materialLayerHeightMm > 0 ? materialLayerHeightMm : 0.08;
    }
    return layerHeightMm ?? selectedLutInfo?.layer_height_mm ?? 0.08;
  }, [layerHeightMm, materialLayerHeightMm, selectedLutInfo?.layer_height_mm, sourceVersion]);

  const face = useMemo(
    () => resolvePlateZFace({ colorMode, structureMode }),
    [colorMode, structureMode],
  );

  const [backingStepMm, setBackingStepMm] = useState<number>(0.2);
  const [draftText, setDraftText] = useState<string>(() =>
    plate.zBoundariesUm.join(", "),
  );
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    setDraftText(plate.zBoundariesUm.join(", "));
    setErrorMsg(null);
  }, [plate.zBoundariesUm]);

  const activeValidationError = useMemo(
    () =>
      validateFlatPlateZBoundaries({
        boundariesUm: plate.zBoundariesUm,
        opticalLayers: effectiveOpticalLayers,
        opticalLayerHeightMm: effectiveOpticalHeightMm,
        backingThicknessMm: spacerThick,
        face,
      }),
    [effectiveOpticalHeightMm, effectiveOpticalLayers, face, plate.zBoundariesUm, spacerThick],
  );

  const commitPlateZBoundaries = (nextBoundaries: number[]) => {
    const latestPlate = workspace.project.getState().document.plate;
    workspace.project.getState().execute({
      type: "set-plate",
      plate: {
        ...latestPlate,
        zBoundariesUm: nextBoundaries,
      },
    });
    setDraftText(nextBoundaries.join(", "));
    setErrorMsg(null);
  };

  const handleGeneratePreset = () => {
    const generated = buildFlatPlateZBoundariesUm({
      opticalLayers: effectiveOpticalLayers,
      opticalLayerHeightMm: effectiveOpticalHeightMm,
      backingThicknessMm: spacerThick,
      backingStepMm,
      face,
    });
    const conflict = validateFlatPlateZBoundaries({
      boundariesUm: generated,
      opticalLayers: effectiveOpticalLayers,
      opticalLayerHeightMm: effectiveOpticalHeightMm,
      backingThicknessMm: spacerThick,
      face,
    });
    if (conflict) {
      setErrorMsg(conflict);
      return;
    }
    commitPlateZBoundaries(generated);
  };

  const handleApplyInput = () => {
    const parsed = parsePlateZBoundariesText(draftText);
    if (!parsed.boundaries) {
      setErrorMsg(parsed.error ?? "Invalid Z boundaries.");
      return;
    }
    if (parsed.boundaries.length > 0) {
      const conflict = validateFlatPlateZBoundaries({
        boundariesUm: parsed.boundaries,
        opticalLayers: effectiveOpticalLayers,
        opticalLayerHeightMm: effectiveOpticalHeightMm,
        backingThicknessMm: spacerThick,
        face,
      });
      if (conflict) {
        setErrorMsg(conflict);
        return;
      }
    }
    commitPlateZBoundaries(parsed.boundaries);
  };

  const totalLayers = plate.zBoundariesUm.length > 1 ? plate.zBoundariesUm.length - 1 : 0;
  const totalHeightMm =
    plate.zBoundariesUm.length > 1
      ? plate.zBoundariesUm[plate.zBoundariesUm.length - 1] / 1000
      : 0;

  return (
    <div
      data-testid="plate-z-plan-section"
      className="flex flex-col gap-2 rounded-lg border border-[var(--studio-line)] bg-[var(--studio-canvas)] p-3"
    >
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-xs font-semibold text-[var(--studio-text)]">
          {t("plate_z_plan_title")}
        </h3>
        <span
          data-testid="plate-z-plan-status"
          className="rounded px-1.5 py-0.5 text-[11px] font-medium"
          style={{
            background: totalLayers > 0 ? "var(--studio-selected)" : "var(--studio-panel)",
            color: totalLayers > 0 ? "var(--studio-text)" : "var(--studio-muted)",
          }}
        >
          {totalLayers > 0
            ? `${t("plate_z_plan_mode_explicit")} · ${totalLayers} (${totalHeightMm.toFixed(2)} mm)`
            : t("plate_z_plan_mode_auto")}
        </span>
      </div>

      <p className="text-[11px] leading-4 text-[var(--studio-muted)]">
        {t("plate_z_plan_hint")}
      </p>

      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-1.5 text-[11px] text-[var(--studio-text)]">
          <span>{t("plate_z_plan_backing_step")}</span>
          <select
            aria-label={t("plate_z_plan_backing_step")}
            data-testid="plate-z-plan-backing-step"
            value={String(backingStepMm)}
            disabled={busy}
            onChange={(event) => setBackingStepMm(Number(event.target.value))}
            className="rounded border border-[var(--studio-line)] bg-[var(--studio-panel)] px-1.5 py-1 text-[11px] text-[var(--studio-text)]"
          >
            {BACKING_STEP_OPTIONS.map((step) => (
              <option key={step} value={String(step)}>
                {`${step.toFixed(2)} mm`}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          data-testid="plate-z-plan-generate-btn"
          disabled={busy}
          onClick={handleGeneratePreset}
          className="rounded border border-[var(--studio-line)] bg-[var(--studio-panel)] px-2 py-1 text-[11px] font-medium text-[var(--studio-text)] hover:bg-[var(--studio-selected)]"
        >
          {t("plate_z_plan_generate_preset")}
        </button>
      </div>

      <label className="flex flex-col gap-1 text-[11px] text-[var(--studio-text)]">
        <span>{t("plate_z_plan_boundaries_label")}</span>
        <div className="flex items-center gap-1.5">
          <input
            type="text"
            aria-label={t("plate_z_plan_boundaries_label")}
            data-testid="plate-z-plan-input"
            value={draftText}
            disabled={busy}
            placeholder="0, 80, 160, 360, 560, 760"
            onChange={(event) => setDraftText(event.target.value)}
            className="min-w-0 flex-1 rounded border border-[var(--studio-line)] bg-[var(--studio-panel)] px-2 py-1 font-mono text-[11px] text-[var(--studio-text)]"
          />
          <button
            type="button"
            data-testid="plate-z-plan-apply-btn"
            disabled={busy}
            onClick={handleApplyInput}
            className="shrink-0 rounded border border-[var(--studio-line)] bg-[var(--studio-selected)] px-2 py-1 text-[11px] font-medium text-[var(--studio-text)]"
          >
            {t("plate_z_plan_apply")}
          </button>
          {plate.zBoundariesUm.length > 0 && (
            <button
              type="button"
              data-testid="plate-z-plan-clear-btn"
              disabled={busy}
              onClick={() => commitPlateZBoundaries([])}
              className="shrink-0 rounded border border-[var(--studio-line)] px-2 py-1 text-[11px] text-[var(--studio-muted)] hover:text-[var(--studio-text)]"
            >
              {t("plate_z_plan_clear")}
            </button>
          )}
        </div>
      </label>

      {(errorMsg || activeValidationError) && (
        <p role="alert" data-testid="plate-z-plan-error" className="text-[11px] text-red-500">
          {errorMsg ?? activeValidationError}
        </p>
      )}
    </div>
  );
}
