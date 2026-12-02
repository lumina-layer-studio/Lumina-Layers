import { useI18n } from "../i18n/context";
import { buildBoxGuideSteps } from "../api/luminaBoxGuidePlan";
import type { LuminaBoxMaterialDataset } from "../api/luminaBoxMaterials";
import type { useLuminaBoxGuided } from "../hooks/useLuminaBoxGuided";
import Button from "./ui/Button";
import { cardClass, cardDividerClass, wellClass } from "./ui/panelPrimitives";

type Props = Pick<ReturnType<typeof useLuminaBoxGuided>, "datasets" | "loading" | "phase" | "generate" | "setGenerate" | "startDataset">
  & { disabled: boolean; fitViewport: boolean };
export default function GuideHistory({ datasets, loading, phase, generate, setGenerate, startDataset, disabled, fitViewport }: Props) {
  const { t } = useI18n();
  const historyItems = datasets.map((item: LuminaBoxMaterialDataset) => ({
    item, itemTotal: buildBoxGuideSteps([item], true).length, missing: buildBoxGuideSteps([item], false).length,
  }));
  return (
    <div className={`${cardClass} flex min-h-[140px] flex-1 flex-col gap-2.5 p-4 text-xs text-slate-600 dark:text-slate-300 ${fitViewport ? "[@media(min-width:1024px)_and_(min-height:700px)]:min-h-0 [@media(min-width:1024px)_and_(min-height:700px)]:overflow-hidden" : ""}`}>
      <div className="flex items-center justify-between gap-2">
        <span className="text-sm font-semibold text-slate-900 dark:text-slate-100">{t("box_setup_history")}</span>
        <span className="rounded-full bg-[var(--surface-well)] px-2 py-0.5 font-mono text-[11px] tabular-nums text-slate-600 dark:text-slate-300">
          {datasets.length}
        </span>
      </div>

      {loading ? (
        <p className="py-2 text-slate-500 dark:text-slate-400">{t("box_setup_loading")}</p>
      ) : historyItems.length > 0 ? (
        <div className="flex min-h-0 flex-1 flex-col gap-1.5 overflow-y-auto pr-0.5">
          {historyItems.map(({ item, itemTotal, missing }) => (
            <div
              key={item.dataset_id}
              className={`${wellClass} flex items-center justify-between gap-3 px-3 py-2`}
            >
              <div className="min-w-0">
                <p className="truncate font-medium text-slate-900 dark:text-slate-100">{item.name}</p>
                <p className="truncate text-[11px] tabular-nums text-slate-500 dark:text-slate-400">
                  {[item.brand, item.material_type].filter(Boolean).join(" · ")}
                  {[item.brand, item.material_type].some(Boolean) ? " · " : ""}
                  {itemTotal - missing}/{itemTotal}
                </p>
              </div>
              <Button
                size="sm"
                variant="secondary"
                disabled={disabled}
                label={t(missing ? "box_setup_continue" : "box_guide_remeasure")}
                onClick={() => startDataset(item, missing === 0)}
              />
            </div>
          ))}
        </div>
      ) : (
        <p className={`${wellClass} min-h-0 overflow-y-auto px-3 py-2.5 text-xs leading-relaxed text-slate-500 dark:text-slate-400`}>
          {t("box_guide_orientation")}
        </p>
      )}

      <div className={`${cardDividerClass} mt-auto flex shrink-0 items-center justify-between gap-2 pt-2.5`}>
        <fieldset disabled={phase === "generating"} className="border-0 p-0">
          <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-slate-700 dark:text-slate-200">
            <input
              type="checkbox"
              className="h-4 w-4 rounded accent-blue-600"
              checked={generate}
              onChange={(event) => setGenerate(event.target.checked)}
            />
            <span>{t("box_guide_auto_generate")}</span>
          </label>
        </fieldset>
        <span className="hidden text-[11px] text-slate-400 sm:inline dark:text-slate-500">
          {t("box_guide_settings")}
        </span>
      </div>
    </div>
  );
}
