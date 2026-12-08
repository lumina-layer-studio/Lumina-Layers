import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { MaterialRegistryCatalogEntry } from "../../../api/types";
import { I18nProvider } from "../../../i18n/context";
import { LibraryIdentity } from "../../ui/LibraryDetails";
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

describe("catalogModel contributor resolution & cloud detail presentation", () => {
  it("prefers display.contributor_name, falls back to calibration_provenance, and filters placeholders", () => {
    expect(
      resolveCatalogContributor(
        buildEntry({
          display: { contributor_name: "大胖肥猫" },
          calibration_provenance: { calibrator_display_name: "w27***44" },
        }),
      ),
    ).toBe("大胖肥猫");

    expect(
      resolveCatalogContributor(
        buildEntry({
          display: { contributor_name: "   " },
          calibration_provenance: { calibrator_display_name: "w27***44" },
        }),
      ),
    ).toBe("w27***44");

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
        calibration_provenance: { calibrator_display_name: "w27***44" },
      }),
      "en",
      "INTL",
    );
    expect(regional.name).toBe("PLA Palette White");
    expect(regional.productCode).toBe("18100");
    expect(regional.contributorName).toBe("w27***44");
    expect(regional.contributor).toBe("w27***44");
  });

  it("keeps outer MaterialCloudCatalogCard concise with official PLA Palette name and code only", () => {
    const entry = buildEntry({
      calibration_provenance: { calibrator_display_name: "w27***44" },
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
    expect(screen.queryByTestId("material-cloud-card-contributor")).toBeNull();
  });

  it("renders fallback contributor in the detail LibraryIdentity panel", () => {
    const entry = buildEntry({
      calibration_provenance: { calibrator_display_name: "w27***44" },
    });
    const display = regionalCatalogDisplay(entry, "zh", "CN");
    render(
      <I18nProvider>
        <LibraryIdentity
          {...display}
          subtitle={`${display.brand} · ${display.materialType}`}
          thumbnail={{ kind: "materials", rgb: display.rgb, display: entry.display }}
        />
      </I18nProvider>,
    );

    expect(screen.getByText("PLA 调色盘 白色")).toBeTruthy();
    expect(screen.getByText("贡献者")).toBeTruthy();
    expect(screen.getByText("w27***44")).toBeTruthy();
  });

  it.each([
    ["原作者未留署名", "原作者未留署名", "原作者未留署名"],
    ["Anonymous", "UNKNOWN", "Lumina 用户"],
    ["未署名", "社区校准者", "匿名用户"],
  ])(
    "omits the contributor row in LibraryIdentity when all attribution fields are placeholders (%s / %s / %s)",
    (contributorPlaceholder, authorPlaceholder, calibratorPlaceholder) => {
      const entry = buildEntry({
        display: {
          ...buildEntry().display,
          contributor_name: contributorPlaceholder,
          author: authorPlaceholder,
        },
        calibration_provenance: {
          calibrator_display_name: calibratorPlaceholder,
        },
      });
      const display = regionalCatalogDisplay(entry, "zh", "CN");
      expect(display.contributorName).toBeUndefined();
      expect(display.contributor).toBeUndefined();
      expect(display.searchText).not.toContain(contributorPlaceholder);

      render(
        <I18nProvider>
          <LibraryIdentity
            {...display}
            subtitle={`${display.brand} · ${display.materialType}`}
            thumbnail={{ kind: "materials", rgb: display.rgb, display: entry.display }}
          />
        </I18nProvider>,
      );

      expect(screen.getByText("PLA 调色盘 白色")).toBeTruthy();
      expect(screen.queryByText("贡献者")).toBeNull();
      expect(screen.queryByText(contributorPlaceholder)).toBeNull();
      expect(screen.queryByText(authorPlaceholder)).toBeNull();
      expect(screen.queryByText(calibratorPlaceholder)).toBeNull();
    },
  );
});
