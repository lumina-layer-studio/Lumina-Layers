import type { DomainLoaderMap } from "./loaderRegistry";
import { registerDomainTranslations, type TranslationEntry } from "../i18n/translations";

type TranslationLoader = () => Promise<Readonly<Record<string, TranslationEntry>>>;

function withDomainTranslations<T>(
  loadModule: () => Promise<T>,
  loadTranslations: TranslationLoader | readonly TranslationLoader[],
): () => Promise<T> {
  const loaders = Array.isArray(loadTranslations) ? loadTranslations : [loadTranslations];
  return async () => {
    const [mod, ...dicts] = await Promise.all([
      loadModule(),
      ...loaders.map((load) => load()),
    ]);
    for (const dict of dicts) {
      registerDomainTranslations(dict);
    }
    return mod;
  };
}

/**
 * Dynamic import map for all lazy business domains, dialogs, and isolated data chunks.
 * Imported ONLY by the thin bootstrap entry (`main.tsx`) and test setup (`setupTests.ts`),
 * never by the app shell or any business domain, so single-domain hash changes only
 * affect the tiny bootstrap entry and never cascade into app-shell or sibling domains.
 *
 * Domain-exclusive translation chunks are fetched in parallel with their domain module
 * and registered before the promise resolves so consumers render with zero key flash.
 */
export const DEFAULT_DOMAIN_LOADERS: DomainLoaderMap = {
  converter3d: () => import("./converter3d"),
  modelSurface3d: () => import("./modelSurface3d"),
  converterAdvanced: withDomainTranslations(
    () => import("./converterAdvanced"),
    () => import("../i18n/domains/converterAdvanced").then((m) => m.converterAdvancedTranslations),
  ),
  materials: withDomainTranslations(
    () => import("./materials"),
    [
      () => import("../i18n/domains/materials").then((m) => m.materialsTranslations),
      // MaterialGamutPanel & MaterialSolverCacheStatusCard reuse LutColorDistributionCharts.
      () => import("../i18n/domains/lut").then((m) => m.lutTranslations),
    ],
  ),
  calibration: withDomainTranslations(
    () => import("./calibration"),
    () => import("../i18n/domains/calibration").then((m) => m.calibrationTranslations),
  ),
  lut: withDomainTranslations(
    () => import("./lut"),
    () => import("../i18n/domains/lut").then((m) => m.lutTranslations),
  ),
  cloudCatalog: withDomainTranslations(
    () => import("./cloudCatalog"),
    () => import("../i18n/domains/cloudCatalog").then((m) => m.cloudCatalogTranslations),
  ),
  workshop: withDomainTranslations(
    () => import("./workshop"),
    () => import("../i18n/domains/workshop").then((m) => m.workshopTranslations),
  ),
  settingsTools: withDomainTranslations(
    () => import("./settingsTools"),
    () => import("../i18n/domains/settingsTools").then((m) => m.settingsToolsTranslations),
  ),
  aboutDialog: () => import("../credits/AboutDialog"),
  announcementDialog: () => import("../components/ui/AnnouncementDialog"),
  announcementsData: () => import("../data/announcements"),
};
