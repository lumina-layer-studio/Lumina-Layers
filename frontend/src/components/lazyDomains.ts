import type { ConverterSubTabId, TabId } from "../types/widget";
import {
  createDomainLazy,
  prefetchDomain,
  type DomainId,
} from "../domains/loaderRegistry";

/* ---------- Retryable lazy React components backed by central domain registry ---------- */

export const LazyScene3D = createDomainLazy("converter3d", "Scene3D", (m) => m.Scene3D);
export const LazyModelSurfaceSelector3D = createDomainLazy(
  "modelSurface3d",
  "ModelSurfaceSelector3D",
  (m) => m.ModelSurfaceSelector3D,
);
export const LazyAboutDialog = createDomainLazy("aboutDialog", "default", (m) => m.default);

export const LazyCalibrationPanel = createDomainLazy("calibration", "CalibrationPanel", (m) => m.CalibrationPanel);
export const LazyExtractorPanel = createDomainLazy("calibration", "ExtractorPanel", (m) => m.ExtractorPanel);
export const LazyExtractorCanvas = createDomainLazy("calibration", "ExtractorCanvas", (m) => m.ExtractorCanvas);
export const LazyColorcheckerConfirmDialogExtractor = createDomainLazy(
  "calibration",
  "ColorcheckerConfirmDialogExtractor",
  (m) => m.ColorcheckerConfirmDialogExtractor,
);
export const LazyGradientCardGeneratePanel = createDomainLazy(
  "calibration",
  "GradientCardGeneratePanel",
  (m) => m.GradientCardGeneratePanel,
);
export const LazyGradientCardExtractPanel = createDomainLazy(
  "calibration",
  "GradientCardExtractPanel",
  (m) => m.GradientCardExtractPanel,
);
export const LazyCalibrationWidgetContent = createDomainLazy(
  "calibration",
  "CalibrationWidgetContent",
  (m) => m.CalibrationWidgetContent,
);
export const LazyExtractorWidgetContent = createDomainLazy(
  "calibration",
  "ExtractorWidgetContent",
  (m) => m.ExtractorWidgetContent,
);

export const LazyResourceCatalogPanel = createDomainLazy(
  "cloudCatalog",
  "ResourceCatalogPanel",
  (m) => m.ResourceCatalogPanel,
);

export const LazyMeasurementRecordsPanel = createDomainLazy("materials", "MeasurementRecordsPanel", (m) => m.MeasurementRecordsPanel);
export const LazyMaterialPluginPanel = createDomainLazy("materials", "MaterialPluginPanel", (m) => m.MaterialPluginPanel);
export const LazyMaterialLibraryPanel = createDomainLazy("materials", "MaterialLibraryPanel", (m) => m.MaterialLibraryPanel);
export const LazyMaterialRecipeQueryPanel = createDomainLazy(
  "materials",
  "MaterialRecipeQueryPanel",
  (m) => m.MaterialRecipeQueryPanel,
);
export const LazyMaterialGamutPanel = createDomainLazy("materials", "MaterialGamutPanel", (m) => m.MaterialGamutPanel);
export const LazyMaterialCachePanel = createDomainLazy("materials", "MaterialCachePanel", (m) => m.MaterialCachePanel);

export const LazyLutLibraryPanel = createDomainLazy("lut", "LutLibraryPanel", (m) => m.LutLibraryPanel);
export const LazyLutComparePanel = createDomainLazy("lut", "LutComparePanel", (m) => m.LutComparePanel);
export const LazyLutManagerPanel = createDomainLazy("lut", "LutManagerPanel", (m) => m.LutManagerPanel);
export const LazyLutDetailsPanel = createDomainLazy("lut", "LutDetailsPanel", (m) => m.LutDetailsPanel);
export const LazyFiveColorQueryPanel = createDomainLazy("lut", "FiveColorQueryPanel", (m) => m.FiveColorQueryPanel);
export const LazyLutManagerWidgetContent = createDomainLazy(
  "lut",
  "LutManagerWidgetContent",
  (m) => m.LutManagerWidgetContent,
);
export const LazyFiveColorWidgetContent = createDomainLazy(
  "lut",
  "FiveColorWidgetContent",
  (m) => m.FiveColorWidgetContent,
);

export const LazyModelSurfaceSettingsWidgetContent = createDomainLazy(
  "converterAdvanced",
  "ModelSurfaceSettingsWidgetContent",
  (m) => m.ModelSurfaceSettingsWidgetContent,
);
export const LazyReliefSettingsWidgetContent = createDomainLazy(
  "converterAdvanced",
  "ReliefSettingsWidgetContent",
  (m) => m.ReliefSettingsWidgetContent,
);
export const LazyOutlineSettingsWidgetContent = createDomainLazy(
  "converterAdvanced",
  "OutlineSettingsWidgetContent",
  (m) => m.OutlineSettingsWidgetContent,
);
export const LazyCloisonneSettingsWidgetContent = createDomainLazy(
  "converterAdvanced",
  "CloisonneSettingsWidgetContent",
  (m) => m.CloisonneSettingsWidgetContent,
);
export const LazyCoatingSettingsWidgetContent = createDomainLazy(
  "converterAdvanced",
  "CoatingSettingsWidgetContent",
  (m) => m.CoatingSettingsWidgetContent,
);
export const LazyKeychainLoopWidgetContent = createDomainLazy(
  "converterAdvanced",
  "KeychainLoopWidgetContent",
  (m) => m.KeychainLoopWidgetContent,
);
export const LazyFridgeMagnetSettingsWidgetContent = createDomainLazy(
  "converterAdvanced",
  "FridgeMagnetSettingsWidgetContent",
  (m) => m.FridgeMagnetSettingsWidgetContent,
);
export const LazyPuzzleSettingsWidgetContent = createDomainLazy(
  "converterAdvanced",
  "PuzzleSettingsWidgetContent",
  (m) => m.PuzzleSettingsWidgetContent,
);
export const LazyColor2DOverlay = createDomainLazy("converterAdvanced", "Color2DOverlay", (m) => m.Color2DOverlay);

export const LazyWorkshopPanel = createDomainLazy("workshop", "WorkshopPanel", (m) => m.WorkshopPanel);
export const LazyWorkshopPluginPanel = createDomainLazy("workshop", "WorkshopPluginPanel", (m) => m.WorkshopPluginPanel);

export const LazyVectorizerPanel = createDomainLazy("settingsTools", "VectorizerPanel", (m) => m.VectorizerPanel);
export const LazySettingsPanel = createDomainLazy("settingsTools", "SettingsPanel", (m) => m.SettingsPanel);
export const LazyAnnouncementDialog = createDomainLazy("announcementDialog", "default", (m) => m.default);
export const LazyBugReportModal = createDomainLazy("settingsTools", "BugReportModal", (m) => m.BugReportModal);
export const LazyNativeMaterialSelectionDialog = createDomainLazy(
  "settingsTools",
  "NativeMaterialSelectionDialog",
  (m) => m.NativeMaterialSelectionDialog,
);
export const LazyTutorialTour = createDomainLazy("settingsTools", "TutorialTour", (m) => m.TutorialTour);
export const LazyTutorialWelcomeDialog = createDomainLazy(
  "settingsTools",
  "TutorialWelcomeDialog",
  (m) => m.TutorialWelcomeDialog,
);

/* ---------- Tab-to-domain mapping & gentle on-hover / on-focus prefetching ---------- */

export const TAB_DOMAIN_MAP: Partial<Record<TabId, DomainId>> = {
  converter: "converter3d",
  calibration: "calibration",
  extractor: "calibration",
  "gradient-card-generate": "calibration",
  "gradient-card-extract": "calibration",
  "material-library": "materials",
  "material-measurements": "materials",
  "material-cloud-sync": "cloudCatalog",
  "material-recipe": "materials",
  "material-gamut": "materials",
  "material-cache": "materials",
  "lut-library": "lut",
  "lut-manager": "lut",
  "lut-cloud-sync": "cloudCatalog",
  "lut-details": "lut",
  "lut-compare": "lut",
  "five-color": "lut",
  vectorizer: "settingsTools",
  workshop: "workshop",
  settings: "settingsTools",
};

export function prefetchTab(tab: TabId): void {
  const domain = tab.startsWith("workshop-plugin:")
    ? "workshop"
    : tab.startsWith("material-plugin:")
      ? "materials"
      : TAB_DOMAIN_MAP[tab];
  if (domain) {
    prefetchDomain(domain);
  }
}

export function prefetchConverterSubTab(subTab: ConverterSubTabId): void {
  if (subTab === "color" || subTab === "advanced") {
    prefetchDomain("converterAdvanced");
  }
}
