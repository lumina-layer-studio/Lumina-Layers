import { useState } from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactNode } from "react";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return {
    ...actual,
    default: {
      get: vi.fn((url: string) => {
        if (url === "/health") {
          return Promise.resolve({
            data: { status: "ok", feedback_upload_enabled: false },
          });
        }
        return Promise.reject(new Error(`unmocked GET ${url}`));
      }),
      post: vi.fn().mockRejectedValue(new Error("unmocked")),
    },
  };
});

vi.mock("../api/converter", () => ({
  fetchLutList: vi.fn().mockResolvedValue({ luts: [] }),
  convertPreview: vi.fn(),
  convertGenerate: vi.fn(),
  getFileUrl: vi.fn(),
  fetchBedSizes: vi.fn().mockResolvedValue({ bed_sizes: [] }),
  uploadHeightmap: vi.fn(),
  fetchLutColors: vi.fn(),
  cropImage: vi.fn(),
  convertBatch: vi.fn(),
  replaceColor: vi.fn(),
}));

vi.mock("../api/slicer", () => ({
  detectSlicers: vi.fn().mockResolvedValue({ slicers: [] }),
  launchSlicer: vi.fn(),
  validateCustomSlicerPath: vi.fn(),
}));

vi.mock("../api/lut", () => ({
  fetchLutInfo: vi.fn(),
  mergeLuts: vi.fn(),
  compareLuts: vi.fn(),
}));

vi.mock("../api/system", () => ({
  clearCache: vi.fn(),
  getPrinters: vi.fn().mockResolvedValue([]),
  getSettings: vi.fn().mockResolvedValue({}),
  saveSettings: vi.fn(),
  getStats: vi.fn().mockResolvedValue({}),
}));

vi.mock("../hooks/useAutoPreview", () => ({ useAutoPreview: vi.fn() }));
vi.mock("../hooks/usePuzzleLayoutPreview", () => ({ usePuzzleLayoutPreview: vi.fn() }));
vi.mock("../hooks/useSessionLease", () => ({ useSessionLease: vi.fn() }));
vi.mock("../hooks/useWorkspaceMode", () => ({
  useWorkspaceMode: () => ({
    width: 1440,
    height: 900,
    dpr: 1,
    mode: "standard",
    isCompact: false,
    isStandard: true,
    isWide: false,
  }),
}));
vi.mock("../integrations/applicationMenu", () => ({
  useApplicationMenuLanguage: vi.fn(),
  useApplicationMenuCommand: vi.fn(),
}));
vi.mock("../components/Scene3D", () => ({
  default: () => <div data-testid="scene-stub" />,
}));
vi.mock("../components/ThemeToggle", () => ({ ThemeToggle: () => null }));
vi.mock("../components/BugReportButton", () => ({ BugReportButton: () => null }));
vi.mock("../components/widget/TabNavBar", () => ({
  default: () => null,
  hasSubTabs: () => false,
  isWorkshopPluginTab: (tab: string) => tab.startsWith("workshop-plugin:"),
}));
vi.mock("../components/widget/SubTabBar", () => ({ default: () => null }));

// Render a real MaterialPickerDialog launcher inside StudioWorkspacePage so the test
// exercises the actual App tree, real useAnnouncement, real useModalOpen,
// real AnnouncementDialog, real MaterialPickerDialog, and real TutorialHost.
vi.mock("../studio/StudioWorkspacePage", async () => {
  const { default: MaterialPickerDialog } = await import("../components/ui/MaterialPickerDialog");
  return {
    default: function StudioWorkspaceMock({ children }: { children: ReactNode }) {
      const [pickerOpen, setPickerOpen] = useState(false);
      const [selectedMaterials, setSelectedMaterials] = useState<string[]>([
        "jayo/white-pla",
      ]);
      return (
        <div>
          <button
            type="button"
            data-testid="open-material-picker"
            onClick={() => setPickerOpen(true)}
          >
            Open Material Picker
          </button>
          <span data-testid="selected-materials-state">
            {selectedMaterials.join(",")}
          </span>
          <MaterialPickerDialog
            open={pickerOpen}
            loading={false}
            materials={[
              {
                directory_name: "jayo/white-pla",
                filename: "white-pla.json",
                material_name: "White PLA",
                brand: "JAYO",
                material_type: "PLA",
                material_profile_id: "profile-white",
                material_file_url: "/api/files/white-pla-material",
                stage_a_params_url: "/api/files/white-pla-stage-a",
                created_at: "2026-04-17T00:00:00Z",
                updated_at: "2026-04-17T00:00:00Z",
                estimated_rgb: [255, 255, 255],
                layer_height_mm: 0.08,
                mean_delta_e: 1.2,
                verification_count: 1,
                verification_history: [],
              } as never,
              {
                directory_name: "jayo/red-pla",
                filename: "red-pla.json",
                material_name: "Red PLA",
                brand: "JAYO",
                material_type: "PLA",
                material_profile_id: "profile-red",
                material_file_url: "/api/files/red-pla-material",
                stage_a_params_url: "/api/files/red-pla-stage-a",
                created_at: "2026-04-17T00:00:00Z",
                updated_at: "2026-04-17T00:00:00Z",
                estimated_rgb: [255, 0, 0],
                layer_height_mm: 0.08,
                mean_delta_e: 1.4,
                verification_count: 1,
                verification_history: [],
              } as never,
            ]}
            initialSelected={selectedMaterials}
            onConfirm={(next) => {
              setSelectedMaterials(next);
              setPickerOpen(false);
            }}
            onCancel={() => setPickerOpen(false)}
          />
          {children}
        </div>
      );
    },
  };
});

import App from "../App";
import { ANNOUNCEMENTS } from "../data/announcements";
import { LATEST_ANNOUNCEMENT_VERSION } from "../data/announcementMeta";
import { DEFAULT_DOMAIN_LOADERS } from "../domains/defaultLoaders";
import {
  registerDomainLoaders,
  resetDomainRegistryForTests,
} from "../domains/loaderRegistry";
import { ANNOUNCEMENT_STORAGE_KEY } from "../hooks/useAnnouncement";
import { translations } from "../i18n/translations";
import { useTutorialStore } from "../stores/tutorialStore";
import { readTutorialProgress, writeTutorialProgress } from "../utils/tutorialProgress";
import AnnouncementDialog from "../components/ui/AnnouncementDialog";
import MaterialPickerDialog from "../components/ui/MaterialPickerDialog";

function createDeferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe("Real App startup modal serialization & mandatory welcome inertness", () => {
  beforeEach(() => {
    localStorage.clear();
    resetDomainRegistryForTests({ keepLoaders: true });
    useTutorialStore.setState({
      phase: "idle",
      stepIndex: 0,
      trigger: "auto",
      startedAtMs: null,
      autoOfferAbortedOnLoadError: false,
    });
  });

  afterEach(() => {
    localStorage.clear();
    resetDomainRegistryForTests();
    registerDomainLoaders(DEFAULT_DOMAIN_LOADERS);
    useTutorialStore.setState({
      phase: "idle",
      stepIndex: 0,
      trigger: "auto",
      startedAtMs: null,
      autoOfferAbortedOnLoadError: false,
    });
    vi.restoreAllMocks();
  });

  it("defers late-arriving startup announcement while MaterialPickerDialog is open, preserves selection and unread state, then shows announcement after picker closes", async () => {
    // Avoid auto tutorial interfering after announcement closes in this test.
    writeTutorialProgress("completed");

    const deferredAnnouncement = createDeferred<{ ANNOUNCEMENTS: typeof ANNOUNCEMENTS }>();
    registerDomainLoaders({
      announcementsData: () => deferredAnnouncement.promise as never,
      announcementDialog: () =>
        Promise.resolve({ default: AnnouncementDialog }) as never,
    });

    let maxAriaModals = 0;
    const observer = new MutationObserver(() => {
      const count = document.querySelectorAll('[aria-modal="true"]').length;
      if (count > maxAriaModals) maxAriaModals = count;
    });
    observer.observe(document.body, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ["aria-modal"],
    });

    try {
      render(<App />);

      // Wait for health check to open AppContent while announcement is still pending.
      const openPickerBtn = await screen.findByTestId("open-material-picker");
      fireEvent.click(openPickerBtn);

      // MaterialPickerDialog is now open; check a second material ("Red PLA").
      const redOption = await screen.findByText("Red PLA");
      fireEvent.click(redOption);
      expect(document.querySelectorAll('[aria-modal="true"]').length).toBe(1);

      // Now the delayed announcement data resolves while MaterialPickerDialog is open.
      await act(async () => {
        deferredAnnouncement.resolve({ ANNOUNCEMENTS });
        await deferredAnnouncement.promise;
      });

      // Announcement MUST NOT appear on top of MaterialPickerDialog (no dual aria-modal).
      expect(
        screen.queryByRole("dialog", { name: translations.announcement_title.zh }),
      ).not.toBeInTheDocument();
      expect(document.querySelectorAll('[aria-modal="true"]').length).toBe(1);
      expect(localStorage.getItem(ANNOUNCEMENT_STORAGE_KEY)).toBeNull();

      // Confirm MaterialPickerDialog -> user's checked material is preserved and saved!
      fireEvent.click(screen.getByRole("button", { name: translations.basic_material_picker_done.zh }));
      expect(screen.getByTestId("selected-materials-state")).toHaveTextContent(
        "jayo/white-pla,jayo/red-pla",
      );

      // Once MaterialPickerDialog closes, the unread announcement appears cleanly!
      expect(
        await screen.findByRole("dialog", { name: translations.announcement_title.zh }),
      ).toBeInTheDocument();
      expect(document.querySelectorAll('[aria-modal="true"]').length).toBe(1);
      expect(maxAriaModals).toBe(1);
      // Still unread until user explicitly marks it read.
      expect(localStorage.getItem(ANNOUNCEMENT_STORAGE_KEY)).toBeNull();
    } finally {
      observer.disconnect();
    }
  });

  it("defers announcement load-error fallback while MaterialPickerDialog is open and shows it after picker closes", async () => {
    writeTutorialProgress("completed");

    const deferredAnnouncement = createDeferred<{ ANNOUNCEMENTS: typeof ANNOUNCEMENTS }>();
    registerDomainLoaders({
      announcementsData: () => deferredAnnouncement.promise as never,
    });

    render(<App />);
    const openPickerBtn = await screen.findByTestId("open-material-picker");
    fireEvent.click(openPickerBtn);
    await screen.findByText("Red PLA");

    await act(async () => {
      deferredAnnouncement.reject(new Error("503 announcementsData"));
      await deferredAnnouncement.promise.catch(() => {});
    });

    // Error fallback MUST wait until MaterialPickerDialog closes.
    expect(screen.queryByTestId("lazy-overlay-error")).not.toBeInTheDocument();
    expect(document.querySelectorAll('[aria-modal="true"]').length).toBe(1);

    // Close MaterialPickerDialog via Escape -> only picker closes, then error fallback appears.
    fireEvent.keyDown(document, { key: "Escape", bubbles: true, cancelable: true });
    expect(await screen.findByTestId("lazy-overlay-error")).toBeInTheDocument();
    expect(document.querySelectorAll('[aria-modal="true"]').length).toBe(1);
  });

  it("consumes Escape strictly on the top-most modal even if AnnouncementDialog and MaterialPickerDialog are stacked, preserving checked materials", async () => {
    const onAnnouncementClose = vi.fn();
    const onPickerCancel = vi.fn();

    function StackedHarness() {
      const [announcementOpen, setAnnouncementOpen] = useState(true);
      return (
        <>
          <MaterialPickerDialog
            open
            loading={false}
            materials={[
              {
                directory_name: "jayo/white-pla",
                filename: "white-pla.json",
                material_name: "White PLA",
                brand: "JAYO",
                material_type: "PLA",
                material_profile_id: "profile-white",
                material_file_url: "/api/files/white-pla-material",
                stage_a_params_url: "/api/files/white-pla-stage-a",
                created_at: "2026-04-17T00:00:00Z",
                updated_at: "2026-04-17T00:00:00Z",
                estimated_rgb: [255, 255, 255],
                layer_height_mm: 0.08,
                mean_delta_e: 1.2,
                verification_count: 1,
                verification_history: [],
              } as never,
              {
                directory_name: "jayo/red-pla",
                filename: "red-pla.json",
                material_name: "Red PLA",
                brand: "JAYO",
                material_type: "PLA",
                material_profile_id: "profile-red",
                material_file_url: "/api/files/red-pla-material",
                stage_a_params_url: "/api/files/red-pla-stage-a",
                created_at: "2026-04-17T00:00:00Z",
                updated_at: "2026-04-17T00:00:00Z",
                estimated_rgb: [255, 0, 0],
                layer_height_mm: 0.08,
                mean_delta_e: 1.4,
                verification_count: 1,
                verification_history: [],
              } as never,
            ]}
            initialSelected={["jayo/white-pla"]}
            onConfirm={vi.fn()}
            onCancel={onPickerCancel}
          />
          <AnnouncementDialog
            open={announcementOpen}
            entry={ANNOUNCEMENTS[0]}
            onClose={() => {
              onAnnouncementClose();
              setAnnouncementOpen(false);
            }}
            onDismissVersion={vi.fn()}
          />
        </>
      );
    }

    render(<StackedHarness />);
    expect(screen.getByRole("dialog", { name: translations.announcement_title.zh })).toBeInTheDocument();

    // First Escape closes ONLY the top-most AnnouncementDialog; MaterialPickerDialog stays open!
    fireEvent.keyDown(document, { key: "Escape", bubbles: true, cancelable: true });
    expect(onAnnouncementClose).toHaveBeenCalledTimes(1);
    expect(onPickerCancel).not.toHaveBeenCalled();
    expect(
      screen.queryByRole("dialog", { name: translations.announcement_title.zh }),
    ).not.toBeInTheDocument();

    // Second Escape now reaches MaterialPickerDialog (now top-most).
    fireEvent.keyDown(document, { key: "Escape", bubbles: true, cancelable: true });
    expect(onPickerCancel).toHaveBeenCalledTimes(1);
  });

  it("marks header and main inert and traps focus while mandatory first-run welcome chunk is pending, and blocks manual tour downgrade", async () => {
    localStorage.setItem(
      ANNOUNCEMENT_STORAGE_KEY,
      JSON.stringify({
        version: LATEST_ANNOUNCEMENT_VERSION,
        dismissedAt: "2026-12-19T00:00:00+08:00",
      }),
    );

    const deferredSettingsTools = createDeferred<Record<string, unknown>>();
    registerDomainLoaders({
      settingsTools: () => deferredSettingsTools.promise as never,
    });

    render(<App />);

    // First-run welcome is offered automatically and its waiting overlay mounts immediately.
    const pendingOverlay = await screen.findByTestId("lazy-overlay-pending");
    expect(useTutorialStore.getState()).toMatchObject({
      phase: "welcome",
      trigger: "auto",
    });

    // Header and main workspace are inert while the mandatory welcome waiting layer is active.
    const header = document.querySelector("header");
    const main = document.querySelector("main");
    expect(header).not.toBeNull();
    expect(main).not.toBeNull();
    expect(header?.hasAttribute("inert")).toBe(true);
    expect(main?.hasAttribute("inert")).toBe(true);

    // Focus is trapped inside the pending overlay; Tab cannot escape to header.
    expect(pendingOverlay).toHaveFocus();
    fireEvent.keyDown(pendingOverlay, { key: "Tab", bubbles: true, cancelable: true });
    expect(pendingOverlay).toHaveFocus();

    // Even attempting startTour("manual") cannot downgrade auto/welcome to manual/touring.
    act(() => {
      useTutorialStore.getState().startTour("manual");
    });
    expect(useTutorialStore.getState()).toMatchObject({
      phase: "welcome",
      trigger: "auto",
    });

    // Single Escape cannot bypass mandatory welcome.
    fireEvent.keyDown(document, { key: "Escape", bubbles: true, cancelable: true });
    expect(useTutorialStore.getState()).toMatchObject({
      phase: "welcome",
      trigger: "auto",
    });
  });

  it("exits first-run settingsTools 503 error dialog on a single click without auto-reopening, releases header/main inert, writes no fake completion, and still allows manual launch from header menu", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    localStorage.setItem(
      ANNOUNCEMENT_STORAGE_KEY,
      JSON.stringify({
        version: LATEST_ANNOUNCEMENT_VERSION,
        dismissedAt: "2026-12-19T00:00:00+08:00",
      }),
    );

    let settingsToolsAttempts = 0;
    registerDomainLoaders({
      settingsTools: () => {
        settingsToolsAttempts += 1;
        return Promise.reject(new Error("503 Service Unavailable: settingsTools"));
      },
    });

    render(<App />);

    // First-run auto-offer hits persistent 503 and shows the error dialog while header/main are inert.
    expect(await screen.findByTestId("lazy-overlay-error")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(translations.tutorial_load_failed.zh);
    const header = document.querySelector("header");
    const main = document.querySelector("main");
    expect(header?.hasAttribute("inert")).toBe(true);
    expect(main?.hasAttribute("inert")).toBe(true);
    const attemptsBeforeExit = settingsToolsAttempts;
    expect(attemptsBeforeExit).toBeGreaterThanOrEqual(1);

    // Click "退出引导" once -> error dialog disappears and MUST NOT auto-reopen.
    fireEvent.click(screen.getByRole("button", { name: translations.tutorial_exit_restore.zh }));

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.queryByTestId("lazy-overlay-error")).not.toBeInTheDocument();
    expect(document.querySelectorAll('[aria-modal="true"]').length).toBe(0);
    expect(settingsToolsAttempts).toBe(attemptsBeforeExit);
    expect(useTutorialStore.getState()).toMatchObject({
      phase: "idle",
      autoOfferAbortedOnLoadError: true,
    });
    expect(header?.hasAttribute("inert")).toBe(false);
    expect(main?.hasAttribute("inert")).toBe(false);
    expect(readTutorialProgress()).toBeNull();

    // Manually launching the tutorial from the header menu clears the session guard and triggers a fresh load.
    fireEvent.click(screen.getByTestId("header-menu-button"));
    const manualLauncher = await screen.findByTestId("tutorial-launcher-button");
    fireEvent.click(manualLauncher);

    expect(await screen.findByTestId("lazy-overlay-error")).toBeInTheDocument();
    expect(settingsToolsAttempts).toBeGreaterThan(attemptsBeforeExit);
    expect(useTutorialStore.getState()).toMatchObject({
      phase: "touring",
      trigger: "manual",
      autoOfferAbortedOnLoadError: false,
    });
    expect(readTutorialProgress()).toBeNull();
  });
});
