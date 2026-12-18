import { effectiveCoatingEnabled, effectiveViewingFace } from "../../stores/converter/sources";
import { useConverterStore } from "../../stores/converter";
import { useI18n } from "../../i18n/context";
import Checkbox from "../ui/Checkbox";
import Slider from "../ui/Slider";
import { WIKI_DOCS } from "../../utils/wikiDocs";

export default function CoatingSettings() {
  const { t } = useI18n();
  const modelSurfaceEnabled = useConverterStore((s) => s.modelSurfaceEnabled);
  const coatingEnabled = useConverterStore(effectiveCoatingEnabled);
  const coating_height_mm = useConverterStore((s) => s.coating_height_mm);
  const faceUp = useConverterStore((s) => effectiveViewingFace(s) === "up");
  const setEnableCoating = useConverterStore((s) => s.setEnableCoating);
  const setCoatingHeightMm = useConverterStore((s) => s.setCoatingHeightMm);

  return (
    <div className="flex flex-col gap-4" data-tutorial="coating-settings">
      <Checkbox
        label={t("coating_enable")}
        checked={coatingEnabled}
        disabled={modelSurfaceEnabled}
        onChange={setEnableCoating}
        tooltip={t("coating_enable_hint")}
        wikiPath={WIKI_DOCS.transparentCoating}
      />
      {modelSurfaceEnabled && (
        <p className="-mt-3 text-xs leading-5 text-slate-500 dark:text-slate-400">
          {t("coating_disabled_model_surface")}
        </p>
      )}
      {coatingEnabled && faceUp && <p className="text-sm text-[var(--text-secondary)]">{t("coating_face_up_hint")}</p>}
      {coatingEnabled && (
        <Slider
          label={t("coating_height")}
          tooltip={t("coating_height_hint")}
          wikiPath={WIKI_DOCS.transparentCoating}
          value={coating_height_mm}
          min={0.04}
          max={0.12}
          step={0.02}
          unit="mm"
          onChange={setCoatingHeightMm}
        />
      )}
    </div>
  );
}
