import type { DomainLoaderMap } from "./loaderRegistry";

/**
 * Dynamic import map for all lazy business domains, dialogs, and isolated data chunks.
 * Imported ONLY by the thin bootstrap entry (`main.tsx`) and test setup (`setupTests.ts`),
 * never by the app shell or any business domain, so single-domain hash changes only
 * affect the tiny bootstrap entry and never cascade into app-shell or sibling domains.
 */
export const DEFAULT_DOMAIN_LOADERS: DomainLoaderMap = {
  converter3d: () => import("./converter3d"),
  modelSurface3d: () => import("./modelSurface3d"),
  converterAdvanced: () => import("./converterAdvanced"),
  materials: () => import("./materials"),
  calibration: () => import("./calibration"),
  lut: () => import("./lut"),
  cloudCatalog: () => import("./cloudCatalog"),
  workshop: () => import("./workshop"),
  settingsTools: () => import("./settingsTools"),
  aboutDialog: () => import("../credits/AboutDialog"),
  announcementsData: () => import("../data/announcements"),
};
