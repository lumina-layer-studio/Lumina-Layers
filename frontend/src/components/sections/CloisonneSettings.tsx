import { hasOnlySvgInputs, useConverterStore } from "../../stores/converter";
import { useSettingsStore } from "../../stores/settingsStore";
import { useI18n } from "../../i18n/context";
import type {
  CloisonneEnamelMode,
  CloisonneFillMode,
  CloisonneWireProfile,
  CloisonneWireSource,
} from "../../api/types";
import ImageUpload from "../ui/ImageUpload";
import Checkbox from "../ui/Checkbox";
import RadioGroup from "../ui/RadioGroup";
import Slider from "../ui/Slider";
import {
  StatusBanner,
  cardDividerClass,
  dependentGroupClass,
  workstationFieldLabelClass,
} from "../ui/panelPrimitives";
import { WIKI_DOCS } from "../../utils/wikiDocs";
import { getCloisonneMinWireWidthMm } from "../../utils/cloisonneLimits";

const WIRE_SOURCE_DESC_KEY: Record<CloisonneWireSource, string> = {
  custom: "cloisonne_wire_source_desc_custom",
  structural: "cloisonne_wire_source_desc_structural",
  lineart: "cloisonne_wire_source_desc_lineart",
  svg: "cloisonne_wire_source_desc_svg",
  palette: "cloisonne_wire_source_desc_palette",
};

export default function CloisonneSettings() {
  const { t } = useI18n();
  const enable_cloisonne = useConverterStore((s) => s.enable_cloisonne);
  const cloisonne_wire_source = useConverterStore((s) => s.cloisonne_wire_source);
  const cloisonne_fill_mode = useConverterStore((s) => s.cloisonne_fill_mode);
  const cloisonne_enamel_mode = useConverterStore((s) => s.cloisonne_enamel_mode);
  const cloisonne_wire_profile = useConverterStore((s) => s.cloisonne_wire_profile);
  const wire_width_mm = useConverterStore((s) => s.wire_width_mm);
  const wire_height_mm = useConverterStore((s) => s.wire_height_mm);
  const isSvgInput = useConverterStore(hasOnlySvgInputs);
  const batch = useConverterStore((s) => s.batchMode || s.batchFiles.length > 1);
  const file = useConverterStore((s) => s.cloisonneWireMapFile);
  const thumbnail = useConverterStore((s) => s.cloisonneWireMapThumbnailUrl);
  const warning = useConverterStore((s) => s.cloisonneWireMapWarning);
  const uploading = useConverterStore((s) => s.cloisonneWireMapUploading);
  const invert = useConverterStore((s) => s.cloisonne_wire_map_invert);
  const setInvert = useConverterStore((s) => s.setCloisonneWireMapInvert);
  const selectMap = useConverterStore((s) => s.setCloisonneWireMapFile);
  const uploadMap = useConverterStore((s) => s.uploadCloisonneWireMap);
  const clearMap = useConverterStore((s) => s.clearCloisonneWireMap);
  const nozzleSize = useSettingsStore((s) => s.nozzleSize);

  const setEnableCloisonne = useConverterStore((s) => s.setEnableCloisonne);
  const setCloisonneWireSource = useConverterStore((s) => s.setCloisonneWireSource);
  const setCloisonneFillMode = useConverterStore((s) => s.setCloisonneFillMode);
  const setCloisonneEnamelMode = useConverterStore((s) => s.setCloisonneEnamelMode);
  const setCloisonneWireProfile = useConverterStore((s) => s.setCloisonneWireProfile);
  const setWireWidthMm = useConverterStore((s) => s.setWireWidthMm);
  const setWireHeightMm = useConverterStore((s) => s.setWireHeightMm);

  const wireWidthViolation = enable_cloisonne
    ? getCloisonneMinWireWidthMm(wire_width_mm, nozzleSize)
    : null;
  const wireSourceDescription = cloisonne_wire_source === "custom" && cloisonne_fill_mode === "empty"
    ? "cloisonne_wire_source_desc_custom_empty"
    : WIRE_SOURCE_DESC_KEY[cloisonne_wire_source];

  return (
    <div className="flex flex-col gap-3">
      <Checkbox
        label={t("cloisonne_enable")}
        checked={enable_cloisonne}
        onChange={setEnableCloisonne}
        tooltip={t("cloisonne_enable_hint")}
        wikiPath={WIKI_DOCS.cloisonne}
      />
      {enable_cloisonne && (
        <div className={dependentGroupClass}>
          <div className="flex flex-col gap-1 [&_.grid]:gap-x-2 [&_label]:gap-1.5">
            <RadioGroup
              label={t("cloisonne_wire_source")}
              tooltip={t("cloisonne_wire_source_hint")}
              wikiPath={WIKI_DOCS.cloisonne}
              value={cloisonne_wire_source}
              columns={2}
              disabledValues={[...(isSvgInput ? [] : ["svg"]), ...(batch ? ["custom"] : [])]}
              options={[
                { value: "structural", label: t("cloisonne_wire_source_structural") },
                { value: "lineart", label: t("cloisonne_wire_source_lineart") },
                { value: "svg", label: t("cloisonne_wire_source_svg") },
                { value: "palette", label: t("cloisonne_wire_source_palette") },
                { value: "custom", label: t("cloisonne_wire_source_custom") },
              ]}
              onChange={(v) => setCloisonneWireSource(v as CloisonneWireSource)}
            />
            <p className="text-xs leading-5 text-slate-500 dark:text-slate-400">
              {t(wireSourceDescription)}
            </p>
          </div>

          {cloisonne_wire_source === "custom" && (
            <div className="flex flex-col gap-2">
              <div className="flex items-center justify-between gap-2">
                <span className={workstationFieldLabelClass}>{t("wire_map_image")}</span>
                {file && <button type="button" className="text-xs text-blue-600 hover:underline dark:text-blue-400"
                  onClick={() => void clearMap()}>{t("wire_map_clear")}</button>}
              </div>
              <ImageUpload accept=".png,.jpg,.jpeg,.webp,.bmp,.svg" preview={thumbnail ?? undefined}
                onFileSelect={(selected) => { selectMap(selected); void uploadMap(); }} />
              <Checkbox checked={invert} onChange={setInvert} label={t("wire_map_invert")} tooltip={t("wire_map_invert_hint")} />
              {(warning || !thumbnail) && <StatusBanner tone="warning" role="status">
                {warning || (uploading ? t("wire_map_uploading") : file ? t("wire_map_pending") : t("wire_map_required"))}
              </StatusBanner>}
            </div>
          )}

          <RadioGroup
            label={t("cloisonne_fill_mode")}
            tooltip={t("cloisonne_fill_mode_hint")}
            wikiPath={WIKI_DOCS.cloisonne}
            value={cloisonne_fill_mode}
            columns={2}
            options={[
              { value: "printed", label: t("cloisonne_fill_mode_printed") },
              { value: "empty", label: t("cloisonne_fill_mode_empty") },
            ]}
            onChange={(v) => setCloisonneFillMode(v as CloisonneFillMode)}
          />

          {cloisonne_fill_mode === "printed" && (
            <RadioGroup
              label={t("cloisonne_enamel_mode")}
              tooltip={t("cloisonne_enamel_mode_hint")}
              wikiPath={WIKI_DOCS.cloisonne}
              value={cloisonne_enamel_mode}
              columns={2}
              options={[
                { value: "auto", label: t("cloisonne_enamel_mode_auto") },
                { value: "optical", label: t("cloisonne_enamel_mode_optical") },
                { value: "flat", label: t("cloisonne_enamel_mode_flat") },
              ]}
              onChange={(v) => setCloisonneEnamelMode(v as CloisonneEnamelMode)}
            />
          )}

          <RadioGroup
            label={t("cloisonne_wire_profile")}
            tooltip={t("cloisonne_wire_profile_hint")}
            wikiPath={WIKI_DOCS.cloisonne}
            value={cloisonne_wire_profile}
            columns={2}
            options={[
              { value: "bevel", label: t("cloisonne_wire_profile_bevel") },
              { value: "flat", label: t("cloisonne_wire_profile_flat") },
            ]}
            onChange={(v) => setCloisonneWireProfile(v as CloisonneWireProfile)}
          />

          <div className={cardDividerClass} />

          <div className="flex flex-col gap-2">
            <Slider
              label={t("cloisonne_wire_width")}
              tooltip={t("cloisonne_wire_width_hint")}
              wikiPath={WIKI_DOCS.cloisonne}
              value={wire_width_mm}
              min={0.2}
              max={1.2}
              step={0.04}
              displayDecimals={2}
              unit="mm"
              onChange={setWireWidthMm}
            />
            {wireWidthViolation && (
              <StatusBanner tone="warning" role="status">
                {t("cloisonne_wire_width_too_narrow")
                  .replace("{nozzle}", String(wireWidthViolation.nozzleMm))
                  .replace("{min}", wireWidthViolation.minRequiredMm.toFixed(2))}
              </StatusBanner>
            )}
          </div>

          <Slider
            label={t("cloisonne_wire_height")}
            tooltip={t("cloisonne_wire_height_hint")}
            wikiPath={WIKI_DOCS.cloisonne}
            value={wire_height_mm}
            min={0.04}
            max={1.0}
            step={0.04}
            displayDecimals={2}
            unit="mm"
            onChange={setWireHeightMm}
          />

          <p className="text-xs leading-5 text-slate-500 dark:text-slate-400">
            {t("cloisonne_preview_note")}
          </p>
        </div>
      )}
    </div>
  );
}
