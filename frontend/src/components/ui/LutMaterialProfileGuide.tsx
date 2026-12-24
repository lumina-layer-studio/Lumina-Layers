import { useState } from "react";
import { useI18n } from "../../i18n/context";
import { useWidgetStore } from "../../stores/widgetStore";
import Button from "./Button";
import { cx } from "./panelPrimitives";

export const LUT_MATERIAL_PROFILE_GUIDE_DISMISSED_KEY =
  "lumina.lut-material-profile-guide.dismissed.v1";

export function isLutMaterialProfileGuideDismissed(): boolean {
  try {
    return localStorage.getItem(LUT_MATERIAL_PROFILE_GUIDE_DISMISSED_KEY) === "true";
  } catch {
    return false;
  }
}

export function dismissLutMaterialProfileGuide(): void {
  try {
    localStorage.setItem(LUT_MATERIAL_PROFILE_GUIDE_DISMISSED_KEY, "true");
  } catch {
    /* Keep dismissing in memory when browser storage is unavailable. */
  }
}

interface LutMaterialProfileGuideProps {
  compact?: boolean;
  className?: string;
}

export default function LutMaterialProfileGuide({
  compact = false,
  className,
}: LutMaterialProfileGuideProps) {
  const { t } = useI18n();
  const [dismissed, setDismissed] = useState(isLutMaterialProfileGuideDismissed);

  if (dismissed) return null;

  const handleDismiss = () => {
    dismissLutMaterialProfileGuide();
    setDismissed(true);
  };

  const openMaterialLibrary = () => {
    useWidgetStore.getState().setActiveTab("material-library");
  };

  const openGradientCard = () => {
    useWidgetStore.getState().setActiveTab("gradient-card-generate");
  };

  return (
    <section
      aria-label={t("lut_profile_guide_title")}
      data-testid="lut-material-profile-guide"
      data-compact={compact ? "true" : "false"}
      data-tone="info"
      className={cx(
        "status-banner flex flex-col",
        compact ? "gap-2 px-3 py-2" : "gap-2.5 px-4 py-3",
        className,
      )}
    >
      <div className="flex items-start justify-between gap-2.5">
        <div className="min-w-0 flex-1">
          {!compact && (
            <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-50">
              {t("lut_profile_guide_title")}
            </h3>
          )}
          <p
            className={cx(
              "text-slate-700 dark:text-slate-200",
              compact ? "text-xs leading-5" : "mt-1 text-sm leading-6",
            )}
          >
            {t(compact ? "lut_profile_guide_compact_body" : "lut_profile_guide_body")}
          </p>
        </div>
        <Button
          label={t("lut_profile_guide_dismiss")}
          variant="ghost"
          size="sm"
          onClick={handleDismiss}
          className="shrink-0"
          data-testid="lut-profile-guide-dismiss"
        />
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Button
          label={t("lut_profile_guide_open_library")}
          variant="secondary"
          size="sm"
          onClick={openMaterialLibrary}
          data-testid="lut-profile-guide-library-btn"
        />
        <Button
          label={t("lut_profile_guide_open_gradient")}
          variant="secondary"
          size="sm"
          onClick={openGradientCard}
          data-testid="lut-profile-guide-gradient-btn"
        />
      </div>
    </section>
  );
}
