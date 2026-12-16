import { useEffect, useId, useRef, useState } from "react";
import type { SavedMaterialLibraryItem } from "../../api/types";
import { useI18n } from "../../i18n/context";
import {
  loadMaterialSelectionPresets,
  MATERIAL_PRESET_NAME_LIMIT,
  materialPresetNameKey,
  resolveMaterialSelection,
  snapshotMaterialSelection,
  writeMaterialSelectionPresets,
} from "../../utils/materialSelectionPresets";
import Button from "./Button";
import {
  settingsGroupHeadingClass,
  StatusBanner,
  workstationFieldLabelClass,
  workstationInputClass,
} from "./panelPrimitives";

interface MaterialSelectionPresetsProps {
  catalog: ReadonlyMap<string, SavedMaterialLibraryItem>;
  staged: readonly string[];
  catalogReady: boolean;
  onApply: (selection: string[]) => void;
}

export default function MaterialSelectionPresets({
  catalog,
  staged,
  catalogReady,
  onApply,
}: MaterialSelectionPresetsProps) {
  const { t } = useI18n();
  const titleId = useId();
  const inputId = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const [presets, setPresets] = useState(loadMaterialSelectionPresets);
  const [name, setName] = useState("");
  const [deletingName, setDeletingName] = useState<string | null>(null);
  const [error, setError] = useState<"duplicate" | "storage" | null>(null);
  const [saved, setSaved] = useState(false);
  const snapshot = catalogReady ? snapshotMaterialSelection(staged, catalog) : null;
  const nameKey = materialPresetNameKey(name);

  useEffect(() => { heading.current?.focus(); }, []);

  const persist = (next: typeof presets) => {
    setSaved(false);
    if (!writeMaterialSelectionPresets(next)) {
      setError("storage");
      return false;
    }
    setPresets(next);
    setError(null);
    return true;
  };

  return (
    <section aria-labelledby={titleId} className="dock-scrollbar min-h-0 overflow-y-auto overscroll-contain px-4 py-4 text-[var(--surface-text-muted)] sm:px-6">
      <h3 id={titleId} ref={heading} tabIndex={-1} className={settingsGroupHeadingClass}>
        {t("material_selection_presets_title")}
      </h3>
      <p className="mt-2 text-sm">{t("material_selection_presets_hint")}</p>
      <form className="my-4 flex flex-wrap items-end gap-2" onSubmit={(event) => {
        event.preventDefault();
        if (!snapshot || !nameKey) return;
        if (presets.some((preset) => materialPresetNameKey(preset.name) === nameKey)) {
          setSaved(false);
          setError("duplicate");
          return;
        }
        if (persist([...presets, { name: name.trim(), materials: snapshot }])) {
          setName("");
          setSaved(true);
        }
      }}>
        <div className="min-w-0 flex-1">
          <label htmlFor={inputId} className={workstationFieldLabelClass}>{t("material_selection_presets_name")}</label>
          <input
            id={inputId}
            className={workstationInputClass}
            value={name}
            maxLength={MATERIAL_PRESET_NAME_LIMIT}
            disabled={!snapshot}
            onChange={(event) => { setName(event.target.value); setError(null); setSaved(false); }}
          />
        </div>
        <Button type="submit" label={t("material_selection_presets_save")} disabled={!snapshot || !nameKey} />
      </form>
      {!snapshot && <p className="mb-3 text-sm">{t("material_selection_presets_pick_first")}</p>}
      {error && <StatusBanner role="alert" tone="error" className="mb-3">
        {t(error === "duplicate" ? "material_selection_presets_duplicate" : "material_selection_presets_storage_error")}
      </StatusBanner>}
      {saved && <StatusBanner role="status" tone="success" className="mb-3">
        {t("material_selection_presets_saved")}
      </StatusBanner>}
      {presets.length === 0 ? (
        <p className="text-sm">{t("material_selection_presets_empty")}</p>
      ) : (
        <ul className="divide-y divide-[var(--surface-divider)]">
          {presets.map((preset) => {
            const { selection, unavailable } = resolveMaterialSelection(preset, catalog);
            const confirming = deletingName === preset.name;
            const requestDelete = () => setDeletingName(preset.name);
            return (
              <li key={preset.name} className="flex flex-wrap items-center justify-between gap-2 py-3">
                <div className="min-w-0 break-words">
                  <p className={settingsGroupHeadingClass}>{preset.name}</p>
                  <p className="text-xs">
                    {t("material_selection_presets_count").replace("{count}", String(preset.materials.length))}
                  </p>
                  {catalogReady && unavailable > 0 && (
                    <StatusBanner tone="warning" className="mt-1">
                      {t("material_selection_presets_missing").replace("{count}", String(unavailable))}
                    </StatusBanner>
                  )}
                  {confirming && <p className="text-sm">{t("material_selection_presets_delete_hint")}</p>}
                </div>
                <div className="flex flex-wrap gap-2">
                  {confirming ? <>
                    <Button size="sm" label={t("material_selection_presets_keep")} onClick={() => setDeletingName(null)} />
                    <Button size="sm" tone="danger" label={t("material_selection_presets_confirm_delete")} onClick={() => {
                      if (persist(presets.filter((entry) => entry !== preset))) {
                        setDeletingName(null);
                        heading.current?.focus();
                      }
                    }} />
                  </> : <>
                    <Button size="sm" label={t("material_selection_presets_apply")} disabled={!catalogReady || unavailable > 0} onClick={() => onApply(selection)} />
                    <Button size="sm" tone="danger" label={t("material_selection_presets_delete")} onClick={requestDelete} />
                  </>}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
