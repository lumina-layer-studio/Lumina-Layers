import { useEffect } from "react";
import type { ResourceKind, ResourceSource } from "../api/resources";
import { useI18n } from "../i18n/context";
import { useResourceStore } from "../stores/resourceStore";
import Button from "./ui/Button";
import ResourceSourceSetting from "./ResourceSourceSetting";
import { catalogSourceLabel } from "../utils/resourcePresentation";

export function ResourceCatalogSourceControls({
  kind,
  source: controlledSource,
  onSourceChange,
  open: controlledOpen,
  onOpenChange,
  inlineBar = false,
}: {
  kind: ResourceKind;
  source?: ResourceSource;
  onSourceChange?: (value: ResourceSource) => void;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  inlineBar?: boolean;
}) {
  const { t } = useI18n();
  const pageSource = useResourceStore((state) => state.catalogSource[kind]);
  const setPageSource = useResourceStore((state) => state.setCatalogSource);
  const storeDialogKind = useResourceStore((state) => state.sourceDialogKind);
  const setSourceDialogKind = useResourceStore((state) => state.setSourceDialogKind);
  const library = useResourceStore((state) => state.status?.[kind]);
  const sourceMode = useResourceStore((state) => state.status?.source_settings?.mode);
  const sourceUrl = useResourceStore((state) => state.status?.source_settings?.urls[kind]);
  const health = useResourceStore((state) => state.catalogHealth[kind]);
  const refresh = useResourceStore((state) => state.refresh);

  useEffect(() => {
    if (!useResourceStore.getState().status) void refresh();
  }, [refresh]);

  const source = controlledSource ?? pageSource;
  const setSource = onSourceChange ?? ((value: ResourceSource) => setPageSource(kind, value));
  const dialogOpen = controlledOpen ?? storeDialogKind === kind;
  const setDialogOpen =
    onOpenChange ?? ((next: boolean) => setSourceDialogKind(next ? kind : null));

  const hasOffline = Boolean(library?.seed.available);
  const isDisabled = library?.configured === false;
  const currentHealth = health && sourceUrl && health.sourceUrl === sourceUrl ? health : null;
  const catalogLabel = t(catalogSourceLabel(sourceMode, library?.provider));
  const statusLabel = t(catalogSourceLabel(sourceMode, library?.provider, library?.configured));
  const statusDotClass = isDisabled
    ? "bg-slate-400 dark:bg-slate-500"
    : currentHealth?.state === "error"
      ? "bg-red-500"
      : currentHealth?.state === "cached"
        ? "bg-amber-500"
        : currentHealth?.state === "ready"
          ? "bg-emerald-500"
          : "bg-slate-400 dark:bg-slate-500";
  const active = hasOffline && isDisabled ? "offline" : source;

  const sourceSelector =
    hasOffline || source === "offline" ? (
      <div className="inline-flex items-center gap-0.5 rounded-lg bg-[var(--surface-well)] p-0.5">
        <Button
          label={catalogLabel}
          variant="ghost"
          size="sm"
          active={active === "cloud"}
          disabled={isDisabled}
          onClick={() => setSource("cloud")}
        />
        <Button
          label={t("resources_offline_catalog")}
          variant="ghost"
          size="sm"
          active={active === "offline"}
          onClick={() => setSource("offline")}
        />
      </div>
    ) : (
      <span className="inline-flex min-h-8 items-center gap-2 px-1 text-xs font-medium text-slate-600 dark:text-slate-300">
        <span aria-hidden="true" className={`h-1.5 w-1.5 rounded-full ${statusDotClass}`} />
        {statusLabel}
      </span>
    );

  if (!inlineBar) {
    return (
      <div
        role="group"
        aria-label={t("resources_catalog_source")}
        data-testid="catalog-source-bar"
        className="flex shrink-0 items-center gap-1.5 text-xs"
      >
        <span aria-hidden="true" className="mx-0.5 h-4 border-l panel-divider" />
        {sourceSelector}
        <ResourceSourceSetting compact kind={kind} open={dialogOpen} onOpenChange={setDialogOpen} />
      </div>
    );
  }

  return (
    <div
      role="group"
      aria-label={t("resources_catalog_source")}
      className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b panel-divider px-4 py-2"
    >
      <div className="flex min-w-0 flex-wrap items-center gap-2">{sourceSelector}</div>
      <ResourceSourceSetting compact kind={kind} open={dialogOpen} onOpenChange={setDialogOpen} />
    </div>
  );
}
