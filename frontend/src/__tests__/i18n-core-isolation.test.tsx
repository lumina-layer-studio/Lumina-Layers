import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

// Use the REAL I18nProvider / useI18n (do not use setupTests.ts mock).
vi.unmock("../i18n/context");

import { I18nProvider } from "../i18n/context";
import {
  registerDomainTranslations,
  resetToCoreTranslationsForTesting,
} from "../i18n/translations";
import { workshopTranslations } from "../i18n/domains/workshop";
import { calibrationTranslations } from "../i18n/domains/calibration";
import { lutTranslations } from "../i18n/domains/lut";
import { materialsTranslations } from "../i18n/domains/materials";
import { settingsToolsTranslations } from "../i18n/domains/settingsTools";
import { converterAdvancedTranslations } from "../i18n/domains/converterAdvanced";
import { cloudCatalogTranslations } from "../i18n/domains/cloudCatalog";
import {
  getDomainSnapshot,
  loadDomain,
  registerDomainLoaders,
  resetDomainRegistryForTests,
} from "../domains/loaderRegistry";
import { DEFAULT_DOMAIN_LOADERS } from "../domains/defaultLoaders";
import { DEFAULT_SETTINGS, useSettingsStore } from "../stores/settingsStore";
import { useConverterStore } from "../stores/converter";
import { useMaterialWorkbenchStore } from "../stores/materialWorkbenchStore";
import MaterialCacheStatusLine from "../components/materialWorkbench/MaterialCacheStatusLine";
import MaterialGamutPanel from "../components/materialWorkbench/MaterialGamutPanel";
import { listGradientCardMaterials } from "../api/extractor";
import {
  fetchMaterialCacheOverview,
  fetchMaterialGamutContributions,
  fetchMaterialGamutCoverage,
} from "../api/materialGamut";
import type {
  MaterialGamutAccuracy,
  MaterialGamutContributionsResponse,
  MaterialGamutCoverageResponse,
} from "../api/types";

vi.mock("../api/extractor", () => ({
  colorcheckerConfirm: vi.fn(),
  colorcheckerRelease: vi.fn(),
  colorcheckerTouch: vi.fn(() => Promise.resolve()),
  listGradientCardMaterials: vi.fn(),
}));

vi.mock("../api/materialGamut", () => ({
  fetchMaterialGamutCoverage: vi.fn(),
  fetchMaterialGamutContributions: vi.fn(),
  fetchMaterialCacheOverview: vi.fn(),
  prepareMaterialDynamicCache: vi.fn(),
  deleteMaterialDynamicCache: vi.fn(),
}));

const INITIAL_WORKBENCH = useMaterialWorkbenchStore.getState();

function makeAccuracy(): MaterialGamutAccuracy {
  return {
    groups: (["all", "neutral", "dark", "skin", "vivid"] as const).map((group) => ({
      group,
      target_count: 100,
      mean_delta_e: 4.5,
    })),
    darkest_lightness: 6,
    lightest_lightness: 89,
  };
}

const EMPTY_SCATTER_COVERAGE: MaterialGamutCoverageResponse = {
  status: "ok",
  message: "ok",
  material_directory_names: ["red_pla"],
  layer_mode: "fixed",
  layer_count: 5,
  min_layer_count: null,
  layer_height_mm: 0.08,
  substrate: "white",
  backing_material_directory_name: null,
  cell_size_delta_e: 5,
  coverage: { reached_cell_count: 1940, reference_cell_count: 8392, percent: 23.12 },
  accuracy: makeAccuracy(),
  color_count: 20795,
  source: { kind: "quick_sample", candidate_budget: 1_048_576, is_complete: false, was_cached: false },
  layer_cap_coverage: [],
  coverage_stats: {
    entry_count: 20795,
    plotted_point_count: 0,
    l_range: { min: 0, max: 0 },
    a_range: { min: 0, max: 0 },
    b_range: { min: 0, max: 0 },
    r_range: { min: 0, max: 0 },
    g_range: { min: 0, max: 0 },
    b_rgb_range: { min: 0, max: 0 },
  },
  lab_points: [],
  lab_points_3d: [],
  lab_hull: [],
  rgb_points: [],
};

const EMPTY_CONTRIBUTIONS: MaterialGamutContributionsResponse = {
  status: "ok",
  message: "ok",
  layer_count: 5,
  cell_size_delta_e: 5,
  is_complete: true,
  baseline: { reached_cell_count: 1940, reference_cell_count: 8392, percent: 23.12 },
  baseline_accuracy: makeAccuracy(),
  items: [],
};

function restoreAllDomainDictionaries() {
  registerDomainTranslations(workshopTranslations);
  registerDomainTranslations(calibrationTranslations);
  registerDomainTranslations(lutTranslations);
  registerDomainTranslations(materialsTranslations);
  registerDomainTranslations(settingsToolsTranslations);
  registerDomainTranslations(converterAdvancedTranslations);
  registerDomainTranslations(cloudCatalogTranslations);
}

describe("Core-only & partial-domain i18n isolation regressions", () => {
  beforeEach(() => {
    resetToCoreTranslationsForTesting();
    resetDomainRegistryForTests();
    registerDomainLoaders(DEFAULT_DOMAIN_LOADERS);
    useSettingsStore.setState({ ...DEFAULT_SETTINGS, language: "zh" });
    useMaterialWorkbenchStore.setState(INITIAL_WORKBENCH, true);
    vi.clearAllMocks();
  });

  afterEach(() => {
    restoreAllDomainDictionaries();
    resetDomainRegistryForTests();
    registerDomainLoaders(DEFAULT_DOMAIN_LOADERS);
    useSettingsStore.setState({ ...DEFAULT_SETTINGS, language: "zh" });
  });

  it("renders MaterialCacheStatusLine in both zh and en with ONLY core translations loaded", async () => {
    vi.mocked(fetchMaterialCacheOverview).mockResolvedValue({
      status: "ok",
      message: "ok",
      material_directory_names: ["red_pla"],
      layer_mode: "fixed",
      layer_count: 5,
      layer_height_mm: 0.08,
      substrate: "white",
      backing_material_directory_name: null,
      fixed: {
        exhaustive_grid_resolutions: [],
        saved_runtime_budgets: [],
      },
      dynamic: null,
    } as never);

    useConverterStore.setState({
      selectedMaterialDirNames: ["red_pla"],
      materialDynamicLayerCountEnabled: false,
      materialLayerCount: 5,
      materialLayerHeightMm: 0.08,
      materialBackingMaterialDirName: null,
    });

    for (const lang of ["zh", "en"] as const) {
      useSettingsStore.setState({ language: lang });
      const { container, unmount } = render(
        <I18nProvider>
          <MaterialCacheStatusLine />
        </I18nProvider>,
      );

      await waitFor(() => {
        const text = container.textContent ?? "";
        expect(text).not.toContain("basic_material_cache_");
        expect(text).not.toContain("basic_material_gamut_");
        if (lang === "zh") {
          expect(text).toContain("管理缓存");
          expect(text).toContain("查看色域");
        } else {
          expect(text).toContain("Manage cache");
          expect(text).toContain("View gamut");
        }
      });

      unmount();
    }
  });

  it("renders MaterialGamutPanel with REAL LutColorDistributionCharts after loading ONLY materials (not lut)", async () => {
    vi.mocked(listGradientCardMaterials).mockResolvedValue({
      status: "ok",
      message: "ok",
      materials: [
        {
          directory_name: "red_pla",
          material_name: "Red PLA",
          brand: "Bambu",
          color_name: "Red",
          hex: "#ff0000",
          material_type: "PLA",
        },
      ],
    } as never);
    vi.mocked(fetchMaterialGamutCoverage).mockResolvedValue(EMPTY_SCATTER_COVERAGE);
    vi.mocked(fetchMaterialGamutContributions).mockResolvedValue(EMPTY_CONTRIBUTIONS);

    // Load ONLY the materials domain — lut domain must remain completely unloaded.
    await loadDomain("materials");
    expect(getDomainSnapshot("materials").status).toBe("loaded");
    expect(getDomainSnapshot("lut").status).toBe("idle");

    useMaterialWorkbenchStore.setState({
      materialDirectoryNames: ["red_pla"],
      layerMode: "fixed",
      layerCount: 5,
      layerHeightMm: 0.08,
      substrate: "white",
      backingDirName: null,
      initialized: true,
    });

    for (const lang of ["zh", "en"] as const) {
      useSettingsStore.setState({ language: lang });
      const { container, unmount } = render(
        <I18nProvider>
          <MaterialGamutPanel />
        </I18nProvider>,
      );

      const calcBtn = screen.getByRole("button", {
        name: lang === "zh" ? "计算覆盖率" : "Calculate coverage",
      });
      fireEvent.click(calcBtn);

      await waitFor(() => {
        const text = container.textContent ?? "";
        expect(text).toContain("23.1%");
        // Real LutColorDistributionCharts must be mounted (not mocked) and contain zero raw lut_details_ keys.
        expect(text).not.toMatch(/lut_details_[a-z0-9_]+/i);
        expect(text).not.toMatch(/material_gamut_[a-z0-9_]+/i);
        expect(text).toContain(lutTranslations.lut_details_lab_chart_title[lang]);
        expect(text).toContain(lutTranslations.lut_details_rgb_chart_title[lang]);
        expect(text).toContain(lutTranslations.lut_details_no_chart_points[lang]);
      });

      unmount();
    }
  });

  it("verifies DEFAULT_DOMAIN_LOADERS actually register each domain dictionary into runtime translations", async () => {
    const sampleKeysByLoader = [
      ["calibration", Object.keys(calibrationTranslations)[0]],
      ["cloudCatalog", Object.keys(cloudCatalogTranslations)[0]],
      ["converterAdvanced", Object.keys(converterAdvancedTranslations)[0]],
      ["lut", Object.keys(lutTranslations)[0]],
      ["materials", Object.keys(materialsTranslations)[0]],
      ["settingsTools", Object.keys(settingsToolsTranslations)[0]],
      ["workshop", Object.keys(workshopTranslations)[0]],
    ] as const;

    const { translations } = await import("../i18n/translations");
    for (const [domain, sampleKey] of sampleKeysByLoader) {
      resetToCoreTranslationsForTesting();
      expect(translations[sampleKey]).toBeUndefined();
      await loadDomain(domain);
      expect(translations[sampleKey]).toBeDefined();
    }
  });
});
