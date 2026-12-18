import { lazy } from "react";
import type { ConverterSubTabId, TabId } from "../types/widget";

/* ---------- Business-domain chunk loaders (1 chunk per domain) ---------- */

const loadConverter3d = () => import("../domains/converter3d");
const loadConverterAdvanced = () => import("../domains/converterAdvanced");
const loadMaterials = () => import("../domains/materials");
const loadCalibration = () => import("../domains/calibration");
const loadLut = () => import("../domains/lut");
const loadCloudCatalog = () => import("../domains/cloudCatalog");
const loadWorkshop = () => import("../domains/workshop");
const loadSettingsTools = () => import("../domains/settingsTools");

/* ---------- Lazy React components ---------- */

export const LazyScene3D = lazy(() =>
  loadConverter3d().then((m) => ({ default: m.Scene3D })),
);
export const LazyCalibrationPanel = lazy(() =>
  loadCalibration().then((m) => ({ default: m.CalibrationPanel })),
);
export const LazyExtractorPanel = lazy(() =>
  loadCalibration().then((m) => ({ default: m.ExtractorPanel })),
);
export const LazyExtractorCanvas = lazy(() =>
  loadCalibration().then((m) => ({ default: m.ExtractorCanvas })),
);
export const LazyColorcheckerConfirmDialogExtractor = lazy(() =>
  loadCalibration().then((m) => ({ default: m.ColorcheckerConfirmDialogExtractor })),
);
export const LazyGradientCardGeneratePanel = lazy(() =>
  loadCalibration().then((m) => ({ default: m.GradientCardGeneratePanel })),
);
export const LazyGradientCardExtractPanel = lazy(() =>
  loadCalibration().then((m) => ({ default: m.GradientCardExtractPanel })),
);
export const LazyResourceCatalogPanel = lazy(() =>
  loadCloudCatalog().then((m) => ({ default: m.ResourceCatalogPanel })),
);
export const LazyMaterialLibraryPanel = lazy(() =>
  loadMaterials().then((m) => ({ default: m.MaterialLibraryPanel })),
);
export const LazyMaterialRecipeQueryPanel = lazy(() =>
  loadMaterials().then((m) => ({ default: m.MaterialRecipeQueryPanel })),
);
export const LazyMaterialGamutPanel = lazy(() =>
  loadMaterials().then((m) => ({ default: m.MaterialGamutPanel })),
);
export const LazyMaterialCachePanel = lazy(() =>
  loadMaterials().then((m) => ({ default: m.MaterialCachePanel })),
);
export const LazyLutLibraryPanel = lazy(() =>
  loadLut().then((m) => ({ default: m.LutLibraryPanel })),
);
export const LazyLutComparePanel = lazy(() =>
  loadLut().then((m) => ({ default: m.LutComparePanel })),
);
export const LazyLutManagerPanel = lazy(() =>
  loadLut().then((m) => ({ default: m.LutManagerPanel })),
);
export const LazyLutDetailsPanel = lazy(() =>
  loadLut().then((m) => ({ default: m.LutDetailsPanel })),
);
export const LazyFiveColorQueryPanel = lazy(() =>
  loadLut().then((m) => ({ default: m.FiveColorQueryPanel })),
);
export const LazyVectorizerPanel = lazy(() =>
  loadSettingsTools().then((m) => ({ default: m.VectorizerPanel })),
);
export const LazyWorkshopPanel = lazy(() =>
  loadWorkshop().then((m) => ({ default: m.WorkshopPanel })),
);
export const LazySettingsPanel = lazy(() =>
  loadSettingsTools().then((m) => ({ default: m.SettingsPanel })),
);
export const LazyAnnouncementDialog = lazy(() =>
  loadSettingsTools().then((m) => ({ default: m.AnnouncementDialog })),
);
export const LazyBugReportModal = lazy(() =>
  loadSettingsTools().then((m) => ({ default: m.BugReportModal })),
);
export const LazyNativeMaterialSelectionDialog = lazy(() =>
  loadSettingsTools().then((m) => ({ default: m.NativeMaterialSelectionDialog })),
);

/* ---------- Gentle on-hover / on-focus prefetching ---------- */

const prefetchedKeys = new Set<string>();

function prefetchOnce(key: string, load: () => Promise<unknown>): void {
  if (prefetchedKeys.has(key)) return;
  prefetchedKeys.add(key);
  void load().catch(() => {
    prefetchedKeys.delete(key);
  });
}

const TAB_PREFETCH_LOADERS: Partial<Record<TabId, [string, () => Promise<unknown>]>> = {
  converter: ["converter3d", loadConverter3d],
  calibration: ["calibration", loadCalibration],
  extractor: ["calibration", loadCalibration],
  "gradient-card-generate": ["calibration", loadCalibration],
  "gradient-card-extract": ["calibration", loadCalibration],
  "material-library": ["materials", loadMaterials],
  "material-cloud-sync": ["cloudCatalog", loadCloudCatalog],
  "material-recipe": ["materials", loadMaterials],
  "material-gamut": ["materials", loadMaterials],
  "material-cache": ["materials", loadMaterials],
  "lut-library": ["lut", loadLut],
  "lut-manager": ["lut", loadLut],
  "lut-cloud-sync": ["cloudCatalog", loadCloudCatalog],
  "lut-details": ["lut", loadLut],
  "lut-compare": ["lut", loadLut],
  "five-color": ["lut", loadLut],
  vectorizer: ["settingsTools", loadSettingsTools],
  workshop: ["workshop", loadWorkshop],
  settings: ["settingsTools", loadSettingsTools],
};

export function prefetchTab(tab: TabId): void {
  const entry = TAB_PREFETCH_LOADERS[tab];
  if (entry) {
    prefetchOnce(entry[0], entry[1]);
  }
}

export function prefetchConverterSubTab(subTab: ConverterSubTabId): void {
  if (subTab === "color" || subTab === "advanced") {
    prefetchOnce("converterAdvanced", loadConverterAdvanced);
  }
}
