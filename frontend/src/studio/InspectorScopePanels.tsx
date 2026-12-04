import { useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import { useStore } from "zustand";
import {
  ColorMode,
  ModelingMode,
  StructureMode,
  type BackingOutput,
} from "../api/types";
import { useI18n } from "../i18n/context";
import {
  normalizePlateViewDisplay,
  resolveEffectiveObjectParamsForObject,
  resolvePlateGlobalDefaults,
  type ParamValueSource,
} from "../plate/effectiveObjectParams";
import type { InheritableObjectSettings, InheritableParamKey } from "../plate/types";
import { getProjectWorkspace } from "../plate/workspace";
import { useConverterStore } from "../stores/converter";

export type InspectorScope = "global" | "object";

const HEX_COLOR_RE = /^#[0-9a-fA-F]{6}$/;

interface ScopedFieldProps {
  paramKey: InheritableParamKey;
  label: string;
  mode: InspectorScope;
  source?: ParamValueSource;
  busy: boolean;
  onRestore: (key: InheritableParamKey) => void;
  children: ReactNode;
}

function ScopedFieldRow({
  paramKey,
  label,
  mode,
  source,
  busy,
  onRestore,
  children,
}: ScopedFieldProps) {
  const { t } = useI18n();
  const effectiveSource: ParamValueSource = source ?? "global";
  return (
    <div className="studio-scoped-row" data-testid={`scoped-param-${paramKey}`}>
      <div className="flex items-center justify-between gap-2">
        <span className="min-w-0 truncate text-xs font-medium text-[var(--studio-text)]">
          {label}
        </span>
        {mode === "object" && (
          <div className="flex shrink-0 items-center gap-1">
            <span
              data-testid={`param-source-${paramKey}`}
              data-source={effectiveSource}
              className="studio-source-badge"
            >
              {t(
                effectiveSource === "override"
                  ? "inspector_param_source_override"
                  : "inspector_param_source_global",
              )}
            </span>
            {effectiveSource === "override" && (
              <button
                type="button"
                data-testid={`restore-inherit-${paramKey}`}
                disabled={busy}
                onClick={() => onRestore(paramKey)}
                className="studio-restore-inherit-btn"
              >
                {t("inspector_restore_inherit_btn")}
              </button>
            )}
          </div>
        )}
      </div>
      {children}
    </div>
  );
}

function ScopedNumberInput({
  testId,
  ariaLabel,
  value,
  min,
  max,
  step,
  unit,
  disabled,
  onCommit,
}: {
  testId: string;
  ariaLabel: string;
  value: number;
  min: number;
  max: number;
  step: number;
  unit?: string;
  disabled: boolean;
  onCommit: (next: number) => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);

  useEffect(() => {
    setDraft(null);
  }, [value]);

  const handleChange = (raw: string) => {
    setDraft(raw);
    if (raw.trim() === "") return;
    const parsed = Number(raw);
    if (Number.isFinite(parsed) && parsed >= min && parsed <= max) {
      onCommit(parsed);
    }
  };

  const handleBlur = () => {
    if (draft !== null) {
      const parsed = Number(draft);
      if (draft.trim() !== "" && Number.isFinite(parsed)) {
        const clamped = Math.min(max, Math.max(min, parsed));
        if (clamped !== value) {
          onCommit(clamped);
        }
      }
    }
    setDraft(null);
  };

  return (
    <div className="flex items-center gap-1.5">
      <input
        type="number"
        data-testid={testId}
        aria-label={ariaLabel}
        min={min}
        max={max}
        step={step}
        disabled={disabled}
        value={draft ?? String(value)}
        onChange={(event) => handleChange(event.target.value)}
        onBlur={handleBlur}
        className="w-full rounded-lg border border-[var(--studio-line)] bg-[var(--studio-panel)] px-2 py-1 text-xs text-[var(--studio-text)] tabular-nums"
      />
      {unit && (
        <span className="shrink-0 text-[11px] text-[var(--studio-muted)]">{unit}</span>
      )}
    </div>
  );
}

function ScopedCheckboxControl({
  testId,
  ariaLabel,
  checked,
  disabled,
  onChange,
}: {
  testId: string;
  ariaLabel: string;
  checked: boolean;
  disabled: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-[var(--studio-text)]">
      <input
        type="checkbox"
        data-testid={testId}
        aria-label={ariaLabel}
        checked={checked}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
        className="h-3.5 w-3.5 accent-[var(--md-pink)]"
      />
      <span className="text-[11px] text-[var(--studio-muted)]">
        {checked ? "ON" : "OFF"}
      </span>
    </label>
  );
}

/**
 * Global-only viewport display preferences (`plate.viewDisplay`):
 * background hex color + reset to theme default, and preview opacity (10%-100%).
 * Never sent to backend preview/generation/export.
 */
export function GlobalViewDisplaySection() {
  const { t } = useI18n();
  const workspace = getProjectWorkspace();
  const rawViewDisplay = useStore(workspace.project, (s) => s.document.plate.viewDisplay);
  const viewDisplay = useMemo(
    () => normalizePlateViewDisplay(rawViewDisplay),
    [rawViewDisplay],
  );
  const [bgDraft, setBgDraft] = useState<string | null>(null);

  useEffect(() => {
    setBgDraft(null);
  }, [viewDisplay.backgroundColor]);

  const opacityPercent = Math.round(viewDisplay.opacity * 100);

  const handleHexChange = (raw: string) => {
    setBgDraft(raw);
    const trimmed = raw.trim();
    if (trimmed === "") {
      workspace.updatePlateViewDisplay({ backgroundColor: null });
      return;
    }
    if (HEX_COLOR_RE.test(trimmed)) {
      workspace.updatePlateViewDisplay({ backgroundColor: trimmed.toLowerCase() });
    }
  };

  const handleHexBlur = () => {
    if (bgDraft !== null) {
      const trimmed = bgDraft.trim();
      if (trimmed === "") {
        workspace.updatePlateViewDisplay({ backgroundColor: null });
      } else if (HEX_COLOR_RE.test(trimmed)) {
        workspace.updatePlateViewDisplay({ backgroundColor: trimmed.toLowerCase() });
      }
    }
    setBgDraft(null);
  };

  return (
    <section
      data-testid="global-view-display-section"
      className="studio-scoped-section"
      aria-label={t("inspector_view_display_title")}
    >
      <h3 className="text-xs font-semibold text-[var(--studio-text)]">
        {t("inspector_view_display_title")}
      </h3>

      <div className="studio-scoped-row">
        <div className="flex items-center justify-between gap-2">
          <label
            htmlFor="global-view-bg-input"
            className="text-xs font-medium text-[var(--studio-text)]"
          >
            {t("inspector_view_bg_label")}
          </label>
          <button
            type="button"
            data-testid="global-view-bg-reset"
            disabled={viewDisplay.backgroundColor === null}
            onClick={() => {
              setBgDraft(null);
              workspace.updatePlateViewDisplay({ backgroundColor: null });
            }}
            className="studio-restore-inherit-btn"
          >
            {t("inspector_view_bg_reset")}
          </button>
        </div>
        <div className="flex items-center gap-1.5">
          <input
            type="color"
            aria-label={`${t("inspector_view_bg_label")} picker`}
            value={viewDisplay.backgroundColor ?? "#f5f5f5"}
            onChange={(event) => {
              setBgDraft(null);
              workspace.updatePlateViewDisplay({
                backgroundColor: event.target.value,
              });
            }}
            className="h-7 w-8 shrink-0 cursor-pointer rounded border border-[var(--studio-line)] bg-[var(--studio-panel)] p-0.5"
          />
          <input
            id="global-view-bg-input"
            type="text"
            data-testid="global-view-bg-input"
            placeholder={t("inspector_view_bg_placeholder")}
            value={bgDraft ?? (viewDisplay.backgroundColor ?? "")}
            onChange={(event) => handleHexChange(event.target.value)}
            onBlur={handleHexBlur}
            className="min-w-0 flex-1 rounded-lg border border-[var(--studio-line)] bg-[var(--studio-panel)] px-2 py-1 font-mono text-xs text-[var(--studio-text)]"
          />
        </div>
      </div>

      <div className="studio-scoped-row">
        <div className="flex items-center justify-between gap-2 text-xs">
          <label
            htmlFor="global-view-opacity-slider"
            className="font-medium text-[var(--studio-text)]"
          >
            {t("inspector_view_opacity_label")}
          </label>
          <span
            data-testid="global-view-opacity-value"
            className="font-mono text-[11px] font-semibold tabular-nums text-[var(--studio-muted)]"
          >
            {opacityPercent}%
          </span>
        </div>
        <input
          id="global-view-opacity-slider"
          type="range"
          data-testid="global-view-opacity-slider"
          min={10}
          max={100}
          step={1}
          value={opacityPercent}
          onChange={(event) => {
            const pct = Number(event.target.value);
            if (Number.isFinite(pct)) {
              workspace.updatePlateViewDisplay({ opacity: pct / 100 });
            }
          }}
          className="w-full accent-[var(--md-pink)]"
        />
      </div>
    </section>
  );
}

/**
 * Inheritable core settings (`modeling_mode`, `enable_outline`, `outline_width`,
 * `svg_hole_compensation_enabled`) rendered in either plate-global default mode
 * or per-object override mode with inheritance badges and per-field reset.
 */
export function ScopedInheritableCoreSection({ mode }: { mode: InspectorScope }) {
  const { t } = useI18n();
  const workspace = getProjectWorkspace();
  const plate = useStore(workspace.project, (s) => s.document.plate);
  const current = useStore(workspace.project, (s) =>
    s.document.objects.find((obj) => obj.id === s.selectedObjectId),
  );
  const busy = useStore(workspace.ui, (s) => s.busy);

  const globalDefaults = useMemo(() => resolvePlateGlobalDefaults(plate), [plate]);
  const resolution = useMemo(
    () => (mode === "object" && current ? resolveEffectiveObjectParamsForObject(current, plate) : null),
    [current, mode, plate],
  );

  if (mode === "object" && !resolution) {
    return null;
  }

  const values = resolution ? resolution.values : globalDefaults;
  const sources = resolution?.sources;

  const updateParam = (patch: Partial<InheritableObjectSettings>) => {
    if (mode === "global") {
      void workspace.updateGlobalObjectDefaults(patch);
    } else if (current) {
      void workspace.setObjectParameterOverride(current.id, patch);
    }
  };

  const restoreParam = (key: InheritableParamKey) => {
    if (mode === "object" && current) {
      void workspace.clearObjectParameterOverrides(current.id, [key]);
    }
  };

  return (
    <section
      data-testid={`scoped-core-section-${mode}`}
      className="studio-scoped-section"
      aria-label={t(
        mode === "global" ? "inspector_global_core_title" : "inspector_object_core_title",
      )}
    >
      <h3 className="text-xs font-semibold text-[var(--studio-text)]">
        {t(
          mode === "global" ? "inspector_global_core_title" : "inspector_object_core_title",
        )}
      </h3>

      <ScopedFieldRow
        paramKey="modeling_mode"
        label={t("basic_modeling_mode")}
        mode={mode}
        source={sources?.modeling_mode}
        busy={busy}
        onRestore={restoreParam}
      >
        <select
          data-testid="scoped-input-modeling_mode"
          aria-label={t("basic_modeling_mode")}
          disabled={busy}
          value={values.modeling_mode}
          onChange={(event) => updateParam({ modeling_mode: event.target.value })}
          className="w-full rounded-lg border border-[var(--studio-line)] bg-[var(--studio-panel)] px-2 py-1 text-xs text-[var(--studio-text)]"
        >
          {Object.values(ModelingMode).map((opt) => (
            <option key={opt} value={opt}>
              {t(`modeling_mode.${opt}`)}
            </option>
          ))}
        </select>
      </ScopedFieldRow>

      <ScopedFieldRow
        paramKey="enable_outline"
        label={t("outline_enable")}
        mode={mode}
        source={sources?.enable_outline}
        busy={busy}
        onRestore={restoreParam}
      >
        <ScopedCheckboxControl
          testId="scoped-input-enable_outline"
          ariaLabel={t("outline_enable")}
          checked={values.enable_outline}
          disabled={busy}
          onChange={(checked) => updateParam({ enable_outline: checked })}
        />
      </ScopedFieldRow>

      <ScopedFieldRow
        paramKey="outline_width"
        label={t("outline_width")}
        mode={mode}
        source={sources?.outline_width}
        busy={busy}
        onRestore={restoreParam}
      >
        <ScopedNumberInput
          testId="scoped-input-outline_width"
          ariaLabel={t("outline_width")}
          value={values.outline_width}
          min={0.5}
          max={10}
          step={0.5}
          unit="mm"
          disabled={busy}
          onCommit={(next) => updateParam({ outline_width: next })}
        />
      </ScopedFieldRow>

      <ScopedFieldRow
        paramKey="svg_hole_compensation_enabled"
        label={t("svg_hole_compensation")}
        mode={mode}
        source={sources?.svg_hole_compensation_enabled}
        busy={busy}
        onRestore={restoreParam}
      >
        <ScopedCheckboxControl
          testId="scoped-input-svg_hole_compensation_enabled"
          ariaLabel={t("svg_hole_compensation")}
          checked={values.svg_hole_compensation_enabled}
          disabled={busy}
          onChange={(checked) => updateParam({ svg_hole_compensation_enabled: checked })}
        />
      </ScopedFieldRow>
    </section>
  );
}

/**
 * Inheritable color & matching settings rendered in either plate-global default mode
 * or per-object override mode with inheritance badges and per-field reset.
 */
export function ScopedInheritableColorSection({ mode }: { mode: InspectorScope }) {
  const { t } = useI18n();
  const workspace = getProjectWorkspace();
  const plate = useStore(workspace.project, (s) => s.document.plate);
  const current = useStore(workspace.project, (s) =>
    s.document.objects.find((obj) => obj.id === s.selectedObjectId),
  );
  const busy = useStore(workspace.ui, (s) => s.busy);

  const globalDefaults = useMemo(() => resolvePlateGlobalDefaults(plate), [plate]);
  const resolution = useMemo(
    () => (mode === "object" && current ? resolveEffectiveObjectParamsForObject(current, plate) : null),
    [current, mode, plate],
  );

  if (mode === "object" && !resolution) {
    return null;
  }

  const values = resolution ? resolution.values : globalDefaults;
  const sources = resolution?.sources;
  const quantizeMax = values.quantize_colors_unlocked ? 8192 : 256;

  const updateParam = (patch: Partial<InheritableObjectSettings>) => {
    if (mode === "global") {
      void workspace.updateGlobalObjectDefaults(patch);
    } else if (current) {
      void workspace.setObjectParameterOverride(current.id, patch);
    }
  };

  const restoreParam = (key: InheritableParamKey) => {
    if (mode === "object" && current) {
      void workspace.clearObjectParameterOverrides(current.id, [key]);
    }
  };

  return (
    <section
      data-testid={`scoped-color-section-${mode}`}
      className="studio-scoped-section"
      aria-label={t(
        mode === "global" ? "inspector_global_color_title" : "inspector_object_color_title",
      )}
    >
      <h3 className="text-xs font-semibold text-[var(--studio-text)]">
        {t(
          mode === "global" ? "inspector_global_color_title" : "inspector_object_color_title",
        )}
      </h3>

      <ScopedFieldRow
        paramKey="quantize_colors"
        label={t("adv_quantize_colors")}
        mode={mode}
        source={sources?.quantize_colors}
        busy={busy}
        onRestore={restoreParam}
      >
        <ScopedNumberInput
          testId="scoped-input-quantize_colors"
          ariaLabel={t("adv_quantize_colors")}
          value={values.quantize_colors}
          min={8}
          max={quantizeMax}
          step={8}
          disabled={busy}
          onCommit={(next) => updateParam({ quantize_colors: Math.round(next) })}
        />
      </ScopedFieldRow>

      <ScopedFieldRow
        paramKey="quantize_colors_unlocked"
        label={t("adv_unlock_quantize")}
        mode={mode}
        source={sources?.quantize_colors_unlocked}
        busy={busy}
        onRestore={restoreParam}
      >
        <ScopedCheckboxControl
          testId="scoped-input-quantize_colors_unlocked"
          ariaLabel={t("adv_unlock_quantize")}
          checked={values.quantize_colors_unlocked}
          disabled={busy}
          onChange={(checked) => updateParam({ quantize_colors_unlocked: checked })}
        />
      </ScopedFieldRow>

      <ScopedFieldRow
        paramKey="enable_cleanup"
        label={t("adv_isolated_pixel_cleanup")}
        mode={mode}
        source={sources?.enable_cleanup}
        busy={busy}
        onRestore={restoreParam}
      >
        <ScopedCheckboxControl
          testId="scoped-input-enable_cleanup"
          ariaLabel={t("adv_isolated_pixel_cleanup")}
          checked={values.enable_cleanup}
          disabled={busy}
          onChange={(checked) => updateParam({ enable_cleanup: checked })}
        />
      </ScopedFieldRow>

      <ScopedFieldRow
        paramKey="use_lut_constrained"
        label={t("adv_precise_color_matching")}
        mode={mode}
        source={sources?.use_lut_constrained}
        busy={busy}
        onRestore={restoreParam}
      >
        <ScopedCheckboxControl
          testId="scoped-input-use_lut_constrained"
          ariaLabel={t("adv_precise_color_matching")}
          checked={values.use_lut_constrained}
          disabled={busy}
          onChange={(checked) => updateParam({ use_lut_constrained: checked })}
        />
      </ScopedFieldRow>

      <ScopedFieldRow
        paramKey="auto_dynamic_range"
        label={t("adv_auto_dynamic_range")}
        mode={mode}
        source={sources?.auto_dynamic_range}
        busy={busy}
        onRestore={restoreParam}
      >
        <ScopedCheckboxControl
          testId="scoped-input-auto_dynamic_range"
          ariaLabel={t("adv_auto_dynamic_range")}
          checked={values.auto_dynamic_range}
          disabled={busy}
          onChange={(checked) => updateParam({ auto_dynamic_range: checked })}
        />
      </ScopedFieldRow>

      <ScopedFieldRow
        paramKey="hue_enable"
        label={t("adv_hue_protection")}
        mode={mode}
        source={sources?.hue_enable}
        busy={busy}
        onRestore={restoreParam}
      >
        <ScopedCheckboxControl
          testId="scoped-input-hue_enable"
          ariaLabel={t("adv_hue_protection")}
          checked={values.hue_enable}
          disabled={busy || values.use_lut_constrained}
          onChange={(checked) => updateParam({ hue_enable: checked })}
        />
      </ScopedFieldRow>

      <ScopedFieldRow
        paramKey="chroma_gate"
        label={t("adv_chroma_gate")}
        mode={mode}
        source={sources?.chroma_gate}
        busy={busy}
        onRestore={restoreParam}
      >
        <ScopedNumberInput
          testId="scoped-input-chroma_gate"
          ariaLabel={t("adv_chroma_gate")}
          value={values.chroma_gate}
          min={0}
          max={50}
          step={1}
          disabled={busy || values.use_lut_constrained || !values.hue_enable}
          onCommit={(next) => updateParam({ chroma_gate: Math.round(next) })}
        />
      </ScopedFieldRow>

      <ScopedFieldRow
        paramKey="high_precision_3d_preview"
        label={t("adv_high_precision_3d_preview")}
        mode={mode}
        source={sources?.high_precision_3d_preview}
        busy={busy}
        onRestore={restoreParam}
      >
        <ScopedCheckboxControl
          testId="scoped-input-high_precision_3d_preview"
          ariaLabel={t("adv_high_precision_3d_preview")}
          checked={values.high_precision_3d_preview}
          disabled={busy}
          onChange={(checked) => updateParam({ high_precision_3d_preview: checked })}
        />
      </ScopedFieldRow>
    </section>
  );
}

/**
 * Global-only backing separation option (`plate.separate_backing` & `plate.backing_output`).
 */
export function GlobalBackingSeparationSection() {
  const { t } = useI18n();
  const separateBacking = useConverterStore((s) => s.separate_backing);
  const backingOutput = useConverterStore((s) => s.backingOutput);
  const setSeparateBacking = useConverterStore((s) => s.setSeparateBacking);
  const setBackingOutput = useConverterStore((s) => s.setBackingOutput);
  const canSeparateProjects = useConverterStore(
    (s) =>
      s.structure_mode === StructureMode.SINGLE_SIDED &&
      !s.enable_relief &&
      s.color_mode !== ColorMode.FIVE_COLOR_EXT &&
      !s.batchMode &&
      !s.puzzleEnabled &&
      !s.largeFormatEnabled &&
      !s.modelSurfaceEnabled,
  );

  return (
    <section
      data-testid="global-backing-separation-section"
      className="studio-scoped-section"
      aria-label={t("inspector_global_backing_title")}
    >
      <h3 className="text-xs font-semibold text-[var(--studio-text)]">
        {t("inspector_global_backing_title")}
      </h3>
      <ScopedCheckboxControl
        testId="global-separate-backing-toggle"
        ariaLabel={t("adv_separate_backing")}
        checked={separateBacking}
        disabled={false}
        onChange={setSeparateBacking}
      />
      {separateBacking && canSeparateProjects && (
        <select
          data-testid="global-backing-output-select"
          aria-label={t("adv_backing_output")}
          value={backingOutput}
          onChange={(event) => setBackingOutput(event.target.value as BackingOutput)}
          className="w-full rounded-lg border border-[var(--studio-line)] bg-[var(--studio-panel)] px-2 py-1 text-xs text-[var(--studio-text)]"
        >
          <option value="same_project">{t("adv_backing_output_same")}</option>
          <option value="separate_project">{t("adv_backing_output_separate")}</option>
        </select>
      )}
    </section>
  );
}
