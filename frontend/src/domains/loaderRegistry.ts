import { createElement, lazy, useSyncExternalStore } from "react";
import type { ComponentType } from "react";
import type * as Converter3dDomain from "./converter3d";
import type * as ModelSurface3dDomain from "./modelSurface3d";
import type * as ConverterAdvancedDomain from "./converterAdvanced";
import type * as MaterialsDomain from "./materials";
import type * as CalibrationDomain from "./calibration";
import type * as LutDomain from "./lut";
import type * as CloudCatalogDomain from "./cloudCatalog";
import type * as WorkshopDomain from "./workshop";
import type * as SettingsToolsDomain from "./settingsTools";
import type * as AboutDialogModule from "../credits/AboutDialog";
import type * as AnnouncementDialogModule from "../components/ui/AnnouncementDialog";
import type * as AnnouncementsDataModule from "../data/announcements";

export interface DomainModuleMap {
  converter3d: typeof Converter3dDomain;
  modelSurface3d: typeof ModelSurface3dDomain;
  converterAdvanced: typeof ConverterAdvancedDomain;
  materials: typeof MaterialsDomain;
  calibration: typeof CalibrationDomain;
  lut: typeof LutDomain;
  cloudCatalog: typeof CloudCatalogDomain;
  workshop: typeof WorkshopDomain;
  settingsTools: typeof SettingsToolsDomain;
  aboutDialog: typeof AboutDialogModule;
  announcementDialog: typeof AnnouncementDialogModule;
  announcementsData: typeof AnnouncementsDataModule;
}

export type DomainId = keyof DomainModuleMap;

export type DomainLoaderMap = {
  [K in DomainId]: () => Promise<DomainModuleMap[K]>;
};

export type DomainLoadStatus = "idle" | "loading" | "loaded" | "error";

export interface DomainStateSnapshot {
  status: DomainLoadStatus;
  generation: number;
  error: unknown;
  failureCount: number;
  staleAssetLikely: boolean;
}

interface InternalDomainRecord {
  status: DomainLoadStatus;
  generation: number;
  error: unknown;
  failureCount: number;
  staleAssetLikely: boolean;
  resolved: unknown;
  inFlight: Promise<unknown> | null;
  inFlightHasConsumer: boolean;
  snapshot: DomainStateSnapshot;
}

const ALL_DOMAIN_IDS: readonly DomainId[] = [
  "converter3d",
  "modelSurface3d",
  "converterAdvanced",
  "materials",
  "calibration",
  "lut",
  "cloudCatalog",
  "workshop",
  "settingsTools",
  "aboutDialog",
  "announcementDialog",
  "announcementsData",
];

const STALE_CHUNK_ERROR_PATTERNS = [
  /ChunkLoadError/i,
  /Failed to fetch dynamically imported module/i,
  /Importing a module script failed/i,
  /error loading dynamically imported module/i,
  /Unable to preload CSS/i,
  /Loading chunk [\w-]+ failed/i,
  /Failed to load module script/i,
  /MIME type/i,
];

export function isLikelyStaleChunkError(error: unknown): boolean {
  if (!error) return false;
  const text =
    error instanceof Error
      ? `${error.name}: ${error.message}`
      : typeof error === "string"
        ? error
        : String(error);
  return STALE_CHUNK_ERROR_PATTERNS.some((pattern) => pattern.test(text));
}

function makeRecord(): InternalDomainRecord {
  const snapshot: DomainStateSnapshot = {
    status: "idle",
    generation: 0,
    error: null,
    failureCount: 0,
    staleAssetLikely: false,
  };
  return {
    status: "idle",
    generation: 0,
    error: null,
    failureCount: 0,
    staleAssetLikely: false,
    resolved: undefined,
    inFlight: null,
    inFlightHasConsumer: false,
    snapshot,
  };
}

const loaders: Partial<DomainLoaderMap> = {};
const records = new Map<DomainId, InternalDomainRecord>();
const domainListeners = new Map<DomainId, Set<() => void>>();
const globalLoadingListeners = new Set<() => void>();
const lazyComponentCache = new Map<string, ComponentType<Record<string, unknown>>>();

function getRecord(domainId: DomainId): InternalDomainRecord {
  let rec = records.get(domainId);
  if (!rec) {
    rec = makeRecord();
    records.set(domainId, rec);
  }
  return rec;
}

function publishSnapshot(domainId: DomainId, rec: InternalDomainRecord): void {
  rec.snapshot = {
    status: rec.status,
    generation: rec.generation,
    error: rec.error,
    failureCount: rec.failureCount,
    staleAssetLikely: rec.staleAssetLikely,
  };
  const listeners = domainListeners.get(domainId);
  if (listeners) {
    for (const listener of listeners) {
      listener();
    }
  }
  for (const listener of globalLoadingListeners) {
    listener();
  }
}

export function registerDomainLoaders(nextLoaders: Partial<DomainLoaderMap>): void {
  Object.assign(loaders, nextLoaders);
}

export function resetDomainRegistryForTests(options?: { keepLoaders?: boolean }): void {
  if (!options?.keepLoaders) {
    for (const id of ALL_DOMAIN_IDS) {
      delete loaders[id];
    }
  }
  records.clear();
  lazyComponentCache.clear();
  for (const listeners of domainListeners.values()) {
    for (const listener of listeners) {
      listener();
    }
  }
  for (const listener of globalLoadingListeners) {
    listener();
  }
}

export function getDomainSnapshot(domainId: DomainId): DomainStateSnapshot {
  return getRecord(domainId).snapshot;
}

export function subscribeDomain(domainId: DomainId, listener: () => void): () => void {
  let set = domainListeners.get(domainId);
  if (!set) {
    set = new Set();
    domainListeners.set(domainId, set);
  }
  set.add(listener);
  return () => {
    set?.delete(listener);
  };
}

export function useDomainState(domainId: DomainId): DomainStateSnapshot {
  return useSyncExternalStore(
    (listener) => subscribeDomain(domainId, listener),
    () => getDomainSnapshot(domainId),
    () => getDomainSnapshot(domainId),
  );
}

export function isDomainLoading(domainId: DomainId): boolean {
  const rec = records.get(domainId);
  return Boolean(rec && rec.status === "loading" && rec.inFlightHasConsumer);
}

export function isAnyDomainLoading(): boolean {
  for (const rec of records.values()) {
    if (rec.status === "loading" && rec.inFlightHasConsumer) {
      return true;
    }
  }
  return false;
}

export function subscribeAnyDomainLoading(listener: () => void): () => void {
  globalLoadingListeners.add(listener);
  return () => {
    globalLoadingListeners.delete(listener);
  };
}

export function useAnyDomainLoading(): boolean {
  return useSyncExternalStore(
    subscribeAnyDomainLoading,
    isAnyDomainLoading,
    () => false,
  );
}

export function loadDomain<K extends DomainId>(
  domainId: K,
  options?: { prefetch?: boolean },
): Promise<DomainModuleMap[K]> {
  const rec = getRecord(domainId);
  if (rec.status === "loaded" && rec.resolved !== undefined) {
    return Promise.resolve(rec.resolved as DomainModuleMap[K]);
  }
  if (rec.inFlight) {
    if (!options?.prefetch && !rec.inFlightHasConsumer) {
      rec.inFlightHasConsumer = true;
      publishSnapshot(domainId, rec);
    }
    return rec.inFlight as Promise<DomainModuleMap[K]>;
  }

  let loader = loaders[domainId] as (() => Promise<DomainModuleMap[K]>) | undefined;
  if (!loader && import.meta.env.MODE === "test") {
    loader = () =>
      import("./defaultLoaders").then((m) => m.DEFAULT_DOMAIN_LOADERS[domainId]()) as Promise<
        DomainModuleMap[K]
      >;
  }
  if (!loader) {
    const missingErr = new Error(`Domain loader "${domainId}" is not registered.`);
    if (!options?.prefetch) {
      rec.status = "error";
      rec.error = missingErr;
      rec.failureCount += 1;
      rec.staleAssetLikely = false;
      publishSnapshot(domainId, rec);
    }
    return Promise.reject(missingErr);
  }

  const generationAtStart = rec.generation;
  rec.status = "loading";
  rec.error = null;
  rec.inFlightHasConsumer = !options?.prefetch;

  let promise: Promise<DomainModuleMap[K]>;
  try {
    promise = Promise.resolve(loader());
  } catch (syncError) {
    promise = Promise.reject(syncError);
  }

  const tracked = promise.then(
    (mod) => {
      const isCurrent = records.get(domainId) === rec && rec.generation === generationAtStart;
      if (isCurrent && rec.inFlight === tracked) {
        rec.inFlight = null;
        rec.inFlightHasConsumer = false;
      }
      if (isCurrent) {
        rec.resolved = mod;
        rec.status = "loaded";
        rec.error = null;
        rec.staleAssetLikely = false;
        publishSnapshot(domainId, rec);
      }
      return mod;
    },
    (err) => {
      const isCurrent = records.get(domainId) === rec && rec.generation === generationAtStart;
      const hadConsumer = rec.inFlightHasConsumer;
      if (isCurrent && rec.inFlight === tracked) {
        rec.inFlight = null;
        rec.inFlightHasConsumer = false;
      }
      if (isCurrent) {
        if (hadConsumer) {
          rec.status = "error";
          rec.error = err;
          rec.failureCount += 1;
          rec.staleAssetLikely = isLikelyStaleChunkError(err) || rec.failureCount >= 2;
        } else {
          rec.status = "idle";
          rec.error = null;
        }
        publishSnapshot(domainId, rec);
      }
      throw err;
    },
  );

  rec.inFlight = tracked;
  publishSnapshot(domainId, rec);
  return tracked;
}

export function prefetchDomain(domainId: DomainId): void {
  const rec = getRecord(domainId);
  if (rec.status === "loaded" || rec.status === "loading" || rec.status === "error") {
    return;
  }
  void loadDomain(domainId, { prefetch: true }).catch(() => {
    // Background prefetch failures stay silent; real mount will attempt fresh load.
  });
}

export function retryDomain(domainId: DomainId): void {
  const rec = getRecord(domainId);
  // Never bump generation for an already-loaded domain so healthy sibling
  // consumers keep their mounted component instances and form drafts intact.
  if (rec.status === "loaded" && rec.resolved !== undefined) {
    return;
  }
  rec.inFlight = null;
  rec.inFlightHasConsumer = false;
  rec.resolved = undefined;
  rec.status = "idle";
  rec.error = null;
  rec.generation += 1;
  publishSnapshot(domainId, rec);
}

export function resetFailedDomain(domainId: DomainId): void {
  const rec = getRecord(domainId);
  if (rec.status !== "error") {
    return;
  }
  rec.inFlight = null;
  rec.inFlightHasConsumer = false;
  rec.status = "idle";
  rec.error = null;
  rec.generation += 1;
  publishSnapshot(domainId, rec);
}

export function createDomainLazy<K extends DomainId, P extends object = Record<string, never>>(
  domainId: K,
  exportName: string,
  select: (mod: DomainModuleMap[K]) => ComponentType<P>,
): ComponentType<P> {
  function DomainLazyWrapper(props: P) {
    const generation = useSyncExternalStore(
      (listener) => subscribeDomain(domainId, listener),
      () => getDomainSnapshot(domainId).generation,
      () => getDomainSnapshot(domainId).generation,
    );

    const cacheKey = `${domainId}:${exportName}:${generation}`;
    let LazyComponent = lazyComponentCache.get(cacheKey) as ComponentType<P> | undefined;
    if (!LazyComponent) {
      LazyComponent = lazy(() =>
        loadDomain(domainId).then((mod) => ({ default: select(mod) })),
      ) as unknown as ComponentType<P>;
      lazyComponentCache.set(cacheKey, LazyComponent as ComponentType<Record<string, unknown>>);
    }

    return createElement(LazyComponent, props);
  }

  DomainLazyWrapper.displayName = `DomainLazy(${domainId}.${exportName})`;
  return DomainLazyWrapper;
}
