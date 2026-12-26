import { useMemo } from "react";
import { useStore } from "zustand";
import { useI18n } from "../i18n/context";
import {
  INHERITABLE_PARAM_KEYS,
  resolveEffectiveObjectParamsForObject,
} from "../plate/effectiveObjectParams";
import type { InheritableParamKey } from "../plate/types";
import { getProjectWorkspace } from "../plate/workspace";

function formatParamValue(value: unknown): string {
  if (typeof value === "boolean") return value ? "On" : "Off";
  if (value === null || value === undefined) return "—";
  return String(value);
}

export default function EffectiveParamsTable() {
  const { t, lang } = useI18n();
  const isZh = lang === "zh";
  const workspace = getProjectWorkspace();

  const document = useStore(workspace.project, (s) => s.document);
  const selectedObjectId = useStore(workspace.project, (s) => s.selectedObjectId);
  const busy = useStore(workspace.ui, (s) => s.busy);

  const selectedObject = useMemo(
    () => document.objects.find((obj) => obj.id === selectedObjectId) ?? null,
    [document.objects, selectedObjectId],
  );

  const resolved = useMemo(() => {
    if (!selectedObject) return null;
    return resolveEffectiveObjectParamsForObject(selectedObject, document.plate);
  }, [selectedObject, document.plate]);

  if (!selectedObject || !resolved) {
    return (
      <div className="rounded-lg border border-[var(--md-outline-variant)] bg-[var(--md-surface-container-low)] p-2.5 text-xs text-[var(--md-on-surface-variant)]">
        {t("studio_select_object_hint")}
      </div>
    );
  }

  const overriddenKeys = INHERITABLE_PARAM_KEYS.filter(
    (key) => resolved.sources[key] === "override",
  );

  return (
    <section
      className="rounded-lg border border-[var(--md-outline-variant)] bg-[var(--md-surface-container-low)] p-2.5"
      aria-label={t("studio_effective_params_title")}
    >
      <div className="mb-2 flex items-center justify-between gap-2">
        <span className="text-[11px] font-semibold uppercase tracking-wide text-[var(--md-on-surface-variant)]">
          {t("studio_effective_params_title")}
        </span>
        {overriddenKeys.length > 0 && (
          <button
            type="button"
            disabled={busy}
            onClick={() => void workspace.clearObjectParameterOverrides(selectedObject.id)}
            className="text-[11px] font-medium text-[var(--md-primary)] hover:underline disabled:opacity-50"
          >
            {isZh ? "全部恢复继承" : "Reset all overrides"}
          </button>
        )}
      </div>
      <div className="max-h-60 overflow-y-auto">
        <table className="w-full border-collapse text-[11px]">
          <tbody>
            {INHERITABLE_PARAM_KEYS.map((key: InheritableParamKey) => {
              const isOverride = resolved.sources[key] === "override";
              return (
                <tr
                  key={key}
                  className="border-t border-[var(--md-outline-variant)]/50 first:border-t-0"
                >
                  <td className="py-1 pr-2 font-mono text-[10px] text-[var(--md-on-surface-variant)]">
                    {key}
                  </td>
                  <td className="py-1 pr-2 font-medium text-[var(--md-on-surface)]">
                    {formatParamValue(resolved.values[key])}
                  </td>
                  <td className="py-1 text-right">
                    <span
                      className={`inline-flex rounded-full px-1.5 py-0.5 text-[10px] font-medium ${
                        isOverride
                          ? "bg-[var(--md-primary-container)] text-[var(--md-on-primary-container)]"
                          : "bg-[var(--md-surface-container-high)] text-[var(--md-on-surface-variant)]"
                      }`}
                    >
                      {isOverride
                        ? t("inspector_badge_override")
                        : t("inspector_badge_inherited")}
                    </span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
