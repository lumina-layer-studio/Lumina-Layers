import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { MaterialRegistryCatalogEntry } from "../../../api/types";
import { I18nProvider } from "../../../i18n/context";
import {
  regionalCatalogDisplay,
  resolveCatalogContributor,
} from "../catalogModel";
import MaterialCloudCatalogCard from "../MaterialCloudCatalogCard";

const buildEntry = (
  overrides: Partial<MaterialRegistryCatalogEntry> = {},
): MaterialRegistryCatalogEntry => ({
  material_id: "mat_06216da2e618bb1886bd2b9aa3",
  revision_id: "rev_palette_white",
  content_hash: "sha256:" + "a".repeat(64),
  channel: "community",
  visibility: "community",
  local_directory: "mat_06216da2e618bb1886bd2b9aa3",
  display: {
    brand: "Bambu Lab",
    material_name: "调色盘 白色",
    material_type: "PLA",
    series: "Palette",
    color_name: "白色",
    color_code: "18100",
    estimated_rgb: [182, 193, 204],
    market_names: {
      CN: "PLA 调色盘 白色",
      INTL: "PLA Palette White",
    },
  },
  compatibility: {},
  package_url: "/packages/test.zip",
  package_sha256: "b".repeat(64),
  package_bytes: 3764,
  card_metadata: {
    estimated_rgb: [182, 193, 204],
    layer_height_mm: 0.08,
    mean_delta_e: 1.5,
    verification_count: 1,
  },
  ...overrides,
});

describe("catalogModel contributor resolution & MaterialCloudCatalogCard", () => {
  it("prefers display.contributor_name, falls back to calibration_provenance, and filters placeholders", () => {
    expect(
      resolveCatalogContributor(
        buildEntry({
          display: { contributor_name: "大胖肥猫" },
          calibration_provenance: { calibrator_display_name: "Lumina 用户" },
        }),
      ),
    ).toBe("大胖肥猫");

    expect(
      resolveCatalogContributor(
        buildEntry({
          display: { contributor_name: "   " },
          calibration_provenance: { calibrator_display_name: "Lumina 用户" },
        }),
      ),
    ).toBe("Lumina 用户");

    expect(
      resolveCatalogContributor(
        buildEntry({
          display: { contributor_name: "原作者未留署名" },
          calibration_provenance: { calibrator_display_name: "原作者未留署名" },
        }),
      ),
    ).toBeUndefined();

    const regional = regionalCatalogDisplay(
      buildEntry({
        calibration_provenance: { calibrator_display_name: "Lumina 用户" },
      }),
      "en",
      "INTL",
    );
    expect(regional.name).toBe("PLA Palette White");
    expect(regional.productCode).toBe("18100");
    expect(regional.contributorName).toBe("Lumina 用户");
    expect(regional.contributor).toBe("Lumina 用户");
  });

  it("renders official PLA Palette name, code, and contributor with truncation tooltip", () => {
    const entry = buildEntry({
      calibration_provenance: { calibrator_display_name: "Lumina 用户" },
    });
    render(
      <I18nProvider>
        <MaterialCloudCatalogCard
          entry={entry}
          installState="not_installed"
          isInstalling={false}
          installDisabled={false}
          onInstall={vi.fn()}
        />
      </I18nProvider>,
    );

    expect(screen.getByText("PLA 调色盘 白色")).toBeTruthy();
    expect(screen.getByText(/#18100/)).toBeTruthy();
    const contributorBlock = screen.getByTestId("material-cloud-card-contributor");
    expect(contributorBlock.textContent).toContain("Lumina 用户");
    expect(screen.getByTitle("Lumina 用户")).toBeTruthy();
  });

  it("omits contributor meta when only placeholder attribution exists", () => {
    const entry = buildEntry({
      display: {
        brand: "Bambu Lab",
        material_name: "调色盘 白色",
        contributor_name: "原作者未留署名",
      },
      calibration_provenance: { calibrator_display_name: "原作者未留署名" },
    });
    render(
      <I18nProvider>
        <MaterialCloudCatalogCard
          entry={entry}
          installState="not_installed"
          isInstalling={false}
          installDisabled={false}
          onInstall={vi.fn()}
        />
      </I18nProvider>,
    );

    expect(screen.queryByTestId("material-cloud-card-contributor")).toBeNull();
  });
});
