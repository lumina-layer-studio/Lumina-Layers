import { memo } from "react";
import { useI18n } from "../i18n/context";
import type { BoxMaterialSetup } from "../hooks/useLuminaBoxMaterialSetup";
import Button from "./ui/Button";
import { StatusBanner, wellClass } from "./ui/panelPrimitives";

import { compactBoxInputClass as compactInputClass } from "./ui/panelPrimitives";

const LuminaBoxMaterialSetup = memo(function LuminaBoxMaterialSetup({
  setup,
  ready,
  blockedReason,
  onStart,
}: {
  setup: BoxMaterialSetup;
  ready: boolean;
  blockedReason: string;
  onStart: () => void;
}) {
  const { t } = useI18n();
  const { draft, update, mode, backings } = setup;
  const backingName = (role: "W" | "K") =>
    backings.find((item) => item.material_id === (role === "W" ? draft.whiteId : draft.blackId))?.name;
  const hasReadyWhite = backings.some((item) => item.role === "W");
  const hasReadyBlack = backings.some((item) => item.role === "K");
  const hasBothBackingRoles = hasReadyWhite && hasReadyBlack;

  const startBlockedReason = setup.creating
    ? ""
    : !ready
      ? blockedReason
      : !setup.canCreate
        ? mode === "material"
          ? setup.loading
            ? "box_setup_loading"
            : !setup.validBackings
              ? (hasBothBackingRoles ? "box_setup_blocked_choose_backings" : "box_setup_blocked_need_backings")
              : !draft.name.trim()
                ? "box_setup_blocked_need_name"
                : ""
          : (!draft.whiteName.trim() || !draft.blackName.trim())
            ? "box_setup_blocked_need_pair_names"
            : ""
        : "";

  const showQuickMeasureBackingsInBanner = mode === "material"
    && !setup.loading
    && !hasBothBackingRoles
    && startBlockedReason === "box_setup_blocked_need_backings";

  return (
    <form
      className="flex w-full flex-col gap-2.5"
      data-testid="lumina-box-material-setup"
      onSubmit={(event) => {
        event.preventDefault();
        if (ready && setup.canCreate) onStart();
      }}
    >
      <div>
        <h3 className="text-lg font-semibold tracking-tight text-slate-900 dark:text-slate-50">
          {t(mode === "material" ? "box_setup_title" : "box_setup_pair_title")}
        </h3>
        <p className="mt-1 text-xs leading-relaxed text-slate-600 dark:text-slate-300">
          {t(mode === "material" ? "box_setup_caption" : "box_setup_pair_caption")}
        </p>
      </div>

      <fieldset disabled={setup.creating} className="flex min-w-0 flex-col gap-2.5 border-0 p-0">
        {mode === "material" ? (
          <>
            {/* Row 1: Filament name + Brand + Material type in clean horizontal rhythm */}
            <div className="grid gap-2.5 sm:grid-cols-2">
              <label className="flex min-w-0 flex-col gap-1 text-xs font-medium text-slate-700 dark:text-slate-200">
                <span>{t("box_setup_name")}</span>
                <input
                  className={compactInputClass}
                  required
                  maxLength={120}
                  value={draft.name}
                  placeholder={t("box_setup_name_placeholder")}
                  onChange={(event) => update("name", event.target.value)}
                />
              </label>
              <div className="grid grid-cols-[minmax(0,1.15fr)_minmax(0,0.85fr)] gap-2.5">
                <label className="flex min-w-0 flex-col gap-1 text-xs font-medium text-slate-700 dark:text-slate-200">
                  <span>{t("box_setup_brand")}</span>
                  <input
                    className={compactInputClass}
                    maxLength={120}
                    value={draft.brand}
                    placeholder={t("box_setup_optional")}
                    onChange={(event) => update("brand", event.target.value)}
                  />
                </label>
                <label className="flex min-w-0 flex-col gap-1 text-xs font-medium text-slate-700 dark:text-slate-200">
                  <span>{t("box_setup_type")}</span>
                  <input
                    className={compactInputClass}
                    list="box-material-types"
                    maxLength={64}
                    value={draft.material_type}
                    onChange={(event) => update("material_type", event.target.value)}
                  />
                  <datalist id="box-material-types">
                    {["PLA", "PETG", "ABS", "ASA", "TPU"].map((type) => (
                      <option key={type} value={type} />
                    ))}
                  </datalist>
                </label>
              </div>
            </div>

            {/* Row 2: Full-width Backing pair selector so white & black backing names never truncate */}
            {setup.validBackings ? (
              <details className={`${wellClass} px-3.5 py-2.5 text-xs text-slate-600 dark:text-slate-300`}>
                <summary className="cursor-pointer font-medium text-slate-700 dark:text-slate-200">
                  {t("box_setup_backings")} · {backingName("W")} / {backingName("K")}
                </summary>
                <div className="mt-2.5 space-y-2">
                  <BackingChoices setup={setup} />
                  <div className="flex justify-end">
                    <button
                      type="button"
                      onClick={() => setup.setMode("backings")}
                      className="text-[11px] font-medium text-blue-600 transition-colors hover:text-blue-700 focus-visible:outline-none focus-visible:underline dark:text-blue-400 dark:hover:text-blue-300"
                    >
                      {t("box_setup_measure_new_pair")}
                    </button>
                  </div>
                </div>
              </details>
            ) : (
              <div className={`${wellClass} space-y-2 px-3.5 py-2.5 text-xs text-slate-600 dark:text-slate-300`}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span>
                    {t(setup.loading ? "box_setup_loading" : hasBothBackingRoles ? "box_setup_choose_backings" : "box_setup_need_backings")}
                  </span>
                  {!setup.loading && !showQuickMeasureBackingsInBanner && (
                    <button
                      type="button"
                      onClick={() => setup.setMode("backings")}
                      className="shrink-0 font-medium text-blue-600 transition-colors hover:text-blue-700 focus-visible:outline-none focus-visible:underline dark:text-blue-400 dark:hover:text-blue-300"
                    >
                      {t("box_setup_first_pair")}
                    </button>
                  )}
                </div>
                {!!backings.length && <BackingChoices setup={setup} />}
              </div>
            )}
          </>
        ) : (
          <>
            <div className="grid gap-3 sm:grid-cols-2">
              {(["whiteName", "blackName"] as const).map((key) => (
                <label key={key} className="flex min-w-0 flex-col gap-1 text-xs font-medium text-slate-700 dark:text-slate-200">
                  <span>{t("box_setup_" + key)}</span>
                  <input
                    className={compactInputClass}
                    required
                    maxLength={120}
                    value={draft[key]}
                    onChange={(event) => update(key, event.target.value)}
                  />
                </label>
              ))}
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="flex min-w-0 flex-col gap-1 text-xs font-medium text-slate-700 dark:text-slate-200">
                <span>{t("box_setup_brand")}</span>
                <input
                  className={compactInputClass}
                  maxLength={120}
                  value={draft.brand}
                  placeholder={t("box_setup_optional")}
                  onChange={(event) => update("brand", event.target.value)}
                />
              </label>
              <label className="flex min-w-0 flex-col gap-1 text-xs font-medium text-slate-700 dark:text-slate-200">
                <span>{t("box_setup_type")}</span>
                <input
                  className={compactInputClass}
                  list="box-material-types"
                  maxLength={64}
                  value={draft.material_type}
                  onChange={(event) => update("material_type", event.target.value)}
                />
                <datalist id="box-material-types">
                  {["PLA", "PETG", "ABS", "ASA", "TPU"].map((type) => (
                    <option key={type} value={type} />
                  ))}
                </datalist>
              </label>
            </div>
          </>
        )}

        {setup.error && (
          <StatusBanner
            tone="error"
            className="box-capture-notice"
            action={setup.error === "box_setup_load_failed" ? (
              <Button size="sm" variant="secondary" label={t("lumina_box_material_retry")} onClick={() => void setup.refresh()} />
            ) : undefined}
          >
            <span className="text-xs leading-5">{t(setup.error)}</span>
          </StatusBanner>
        )}

        <div className="flex flex-wrap items-center gap-3 pt-1">
          <Button
            type="submit"
            label={t(setup.creating ? "box_setup_creating" : "box_guide_start")}
            loading={setup.creating}
            disabled={!ready || !setup.canCreate || setup.creating}
            className="min-w-[10rem]"
          />
          {mode === "backings" && (
            <button
              type="button"
              onClick={() => setup.setMode("material")}
              className="text-xs font-medium text-blue-600 transition-colors hover:text-blue-700 focus-visible:outline-none focus-visible:underline dark:text-blue-400 dark:hover:text-blue-300"
            >
              {t("box_setup_back_to_material")}
            </button>
          )}
        </div>

        {startBlockedReason && (
          <StatusBanner
            tone="info"
            role="status"
            className="box-capture-notice"
            data-testid="box-setup-blocked-reason"
            action={showQuickMeasureBackingsInBanner ? (
              <Button
                size="sm"
                variant="secondary"
                label={t("box_setup_first_pair")}
                onClick={() => setup.setMode("backings")}
              />
            ) : undefined}
          >
            <span className="text-xs leading-5">{t(startBlockedReason)}</span>
          </StatusBanner>
        )}
      </fieldset>
    </form>
  );
});

function BackingChoices({ setup }: { setup: BoxMaterialSetup }) {
  const { t } = useI18n();
  return (
    <div className="grid gap-2.5 sm:grid-cols-2">
      {(["W", "K"] as const).map((role) => {
        const field = role === "W" ? "whiteId" : "blackId";
        return (
          <label key={role} className="flex min-w-0 flex-col gap-1 text-xs font-medium text-slate-700 dark:text-slate-200">
            <span className="flex items-center gap-1.5">
              <span
                aria-hidden="true"
                className={`h-2 w-2 rounded-full ${
                  role === "W"
                    ? "bg-white ring-1 ring-slate-300 dark:ring-slate-500"
                    : "bg-slate-900 ring-1 ring-slate-500 dark:ring-slate-400"
                }`}
              />
              {t(role === "W" ? "lumina_box_material_white_backing" : "lumina_box_material_black_backing")}
            </span>
            <select
              className="min-h-9 w-full min-w-0 rounded-lg border border-[var(--surface-card-outline)] bg-[var(--surface-panel-strong)] px-2.5 py-1.5 text-xs text-slate-800 outline-none focus:border-blue-400 focus:ring-4 focus:ring-[var(--focus-ring)] dark:text-slate-100"
              value={setup.draft[field]}
              onChange={(event) => setup.update(field, event.target.value)}
            >
              <option value="">{t("box_setup_choose")}</option>
              {setup.backings
                .filter((item) => item.role === role)
                .map((item) => (
                  <option key={item.material_id} value={item.material_id}>
                    {[item.name, item.brand, item.material_type].filter(Boolean).join(" · ")}
                  </option>
                ))}
            </select>
          </label>
        );
      })}
    </div>
  );
}

export default LuminaBoxMaterialSetup;
