import type { PersonalFilter } from "../api/community";
import { useEffect, useRef, useState } from "react";
import type { ResourceKind, ResourceSource } from "../api/resources";
import { useResourceStore } from "../stores/resourceStore";
import MaterialCloudSyncPanel from "./MaterialCloudSyncPanel";
import LutCloudSyncPanel from "./LutCloudSyncPanel";
import OfflineResourceCatalog from "./OfflineResourceCatalog";
import { ResourceCatalogSourceControls } from "./ResourceCatalogSourceControls";
import { EMPTY_RESOURCE_FILTERS } from "../utils/resourceSearch";

export { ResourceCatalogSourceControls };

export default function ResourceCatalogPanel({
  kind,
  initialSource,
  initialPersonalFilter = "all",
  initialQuery = "",
  hideSourceBar = false,
  onQueryChange,
  onInstalled,
  onSearchInputReady,
}: {
  kind: ResourceKind;
  initialSource?: ResourceSource;
  initialPersonalFilter?: PersonalFilter;
  initialQuery?: string;
  hideSourceBar?: boolean;
  onQueryChange?: (query: string) => void;
  onInstalled?: () => void | Promise<unknown>;
  onSearchInputReady?: (input: HTMLInputElement | null) => void;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const [pickerSource, setPickerSource] = useState(initialSource);
  const [sourceOpen, setSourceOpen] = useState(false);
  const [query, setQuery] = useState(initialQuery);
  const [filters, setFilters] = useState(EMPTY_RESOURCE_FILTERS);
  const filterProps = { filters, onFiltersChange: setFilters };
  const changeQuery = (value: string) => {
    setQuery(value);
    onQueryChange?.(value);
  };
  const pageSource = useResourceStore((state) => state.catalogSource[kind]);
  const setPageSource = useResourceStore((state) => state.setCatalogSource);
  const setSourceDialogKind = useResourceStore((state) => state.setSourceDialogKind);
  const source = pickerSource ?? pageSource;
  const setSource = (value: ResourceSource) => {
    if (initialSource) setPickerSource(value);
    else setPageSource(kind, value);
  };
  const library = useResourceStore((state) => state.status?.[kind]);
  const generation = useResourceStore((state) => state.generation);
  const refresh = useResourceStore((state) => state.refresh);

  useEffect(() => {
    const update = () => {
      void refresh();
    };
    update();
    window.addEventListener("focus", update);
    return () => window.removeEventListener("focus", update);
  }, [refresh]);

  const hasOffline = Boolean(library?.seed.available);
  const isDisabled = library?.configured === false;
  const active = hasOffline && isDisabled ? "offline" : source;

  useEffect(() => {
    if (!onSearchInputReady) return;
    const input = containerRef.current?.querySelector<HTMLInputElement>('input[type="search"]') ?? null;
    onSearchInputReady(input);
  }, [onSearchInputReady, active, kind, generation]);

  const openSourceSettings = () => {
    if (hideSourceBar) setSourceDialogKind(kind);
    else setSourceOpen(true);
  };

  return (
    <div ref={containerRef} className="flex h-full min-h-0 flex-col bg-slate-50 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
      {!hideSourceBar && (
        <ResourceCatalogSourceControls
          kind={kind}
          source={source}
          onSourceChange={setSource}
          open={sourceOpen}
          onOpenChange={setSourceOpen}
          inlineBar
        />
      )}
      <div key={`${kind}:${generation}`} className="min-h-0 flex-1">
        {active === "offline" ? (
          <OfflineResourceCatalog
            {...filterProps}
            key={kind}
            kind={kind}
            initialQuery={query}
            onQueryChange={changeQuery}
            onInstalled={onInstalled}
          />
        ) : kind === "materials" ? (
          <MaterialCloudSyncPanel
            initialPersonalFilter={initialPersonalFilter}
            {...filterProps}
            initialQuery={query}
            onQueryChange={changeQuery}
            onBrowseOffline={hasOffline ? () => setSource("offline") : undefined}
            onOpenSourceSettings={openSourceSettings}
            onInstalled={onInstalled}
          />
        ) : (
          <LutCloudSyncPanel
            initialPersonalFilter={initialPersonalFilter}
            {...filterProps}
            initialQuery={query}
            onQueryChange={changeQuery}
            onBrowseOffline={hasOffline ? () => setSource("offline") : undefined}
            onOpenSourceSettings={openSourceSettings}
            onInstalled={onInstalled}
          />
        )}
      </div>
    </div>
  );
}
