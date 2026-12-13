import type { BoxReflectanceWarning } from "../api/luminaBoxBackedGradient";
import { useI18n } from "../i18n/context";
import Button from "./ui/Button";
import { StatusBanner } from "./ui/panelPrimitives";

interface Props {
  warning: BoxReflectanceWarning;
  stage: "capture" | "fit" | "archive";
  onConfirm?: () => void;
  busy: boolean;
  disabled?: boolean;
}

export default function LuminaBoxReflectanceWarning({ warning, stage, onConfirm, busy, disabled }: Props) {
  const { t } = useI18n();
  const brightWhite = warning.code === "box_bare_white_above_reference";
  const label = stage === "archive" ? "box_bare_white_confirm_archive"
    : stage === "fit" ? "box_bare_white_confirm_fit"
    : brightWhite ? "box_bare_white_confirm" : "box_reflectance_confirm_anomaly";
  return (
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
      {onConfirm && (
        <Button variant="secondary" tone={brightWhite ? "default" : "danger"} label={t(label)}
          loading={busy} disabled={disabled} onClick={onConfirm} />
      )}
    </StatusBanner>
  );
}
