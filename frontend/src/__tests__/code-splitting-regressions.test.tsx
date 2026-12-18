import { useState } from "react";
import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  createDomainLazy,
  getDomainSnapshot,
  loadDomain,
  registerDomainLoaders,
  resetDomainRegistryForTests,
  retryDomain,
} from "../domains/loaderRegistry";
import { DEFAULT_DOMAIN_LOADERS } from "../domains/defaultLoaders";
import { LazyDomainBoundary } from "../components/LazyDomainBoundary";
import AnnouncementDialog from "../components/ui/AnnouncementDialog";
import { TutorialHost } from "../components/tutorial/TutorialHost";
import { useTutorialStore } from "../stores/tutorialStore";
import { WidgetPanel } from "../components/widget/WidgetPanel";
import { useWidgetStore } from "../stores/widgetStore";
import { COLLAPSED_HEIGHT } from "../utils/widgetUtils";
import { useTutorialAnchor } from "../hooks/useTutorialAnchor";
import LutPickerDialog from "../components/ui/LutPickerDialog";
import MaterialPickerDialog from "../components/ui/MaterialPickerDialog";
import { translations } from "../i18n/translations";

function createDeferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  resetDomainRegistryForTests({ keepLoaders: true });
});

afterEach(() => {
  resetDomainRegistryForTests();
  registerDomainLoaders(DEFAULT_DOMAIN_LOADERS);
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("P2-5: Unified cold-load focus handoff for LUT and Material pickers", () => {
  const mockLutCatalog = () => ({
    ResourceCatalogPanel: ({
      onSearchInputReady,
      initialQuery = "",
    }: {
      onSearchInputReady?: (input: HTMLInputElement | null) => void;
      initialQuery?: string;
    }) => (
      <div>
        <input
          type="search"
          aria-label="cloud-search"
          defaultValue={initialQuery}
          ref={(el) => onSearchInputReady?.(el)}
        />
      </div>
    ),
  });

  it("focuses cloud searchbox on cold load for LutPickerDialog, preserves staged count, and handles Escape", async () => {
    const deferred = createDeferred<ReturnType<typeof mockLutCatalog>>();
    registerDomainLoaders({
      cloudCatalog: () => deferred.promise as never,
    });

    const onCancel = vi.fn();
    const onConfirm = vi.fn();
    const trigger = document.createElement("button");
    document.body.appendChild(trigger);
    trigger.focus();

    const { unmount } = render(
      <LutPickerDialog
        open
        brands={[{ value: "bambu", label: "Bambu" }]}
        lutOptions={[{ value: "Bambu Basic", label: "Bambu Basic", brand: "bambu", group: "4-Color" }]}
        selectedBrand="bambu"
        initialSelectedLuts={["Bambu Basic"]}
        onBrandChange={vi.fn()}
        onConfirm={onConfirm}
        onCancel={onCancel}
        onUploadClick={vi.fn()}
        onRefresh={vi.fn()}
        labels={{
          title: "LUT",
          brandLabel: "Brand",
          allGroups: "All",
          upload: "Upload",
          noBrandHint: "No brand",
          noMatchHint: "No match",
          loadingHint: "Loading",
          searchPlaceholder: "Search local",
          selectedCount: "Selected",
          deselectAll: "Clear",
          confirm: "Confirm",
          cancel: "Cancel",
          refreshTooltip: "Refresh",
        }}
      />,
    );

    // Switch to cloud catalog while chunk is still pending
    fireEvent.click(screen.getByRole("button", { name: translations.resources_browse_public.zh }));
    expect(screen.queryByRole("searchbox", { name: "cloud-search" })).not.toBeInTheDocument();

    // Resolve chunk cold -> searchbox receives focus
    await act(async () => {
      deferred.resolve(mockLutCatalog());
      await deferred.promise;
    });

    const cloudSearch = await screen.findByRole("searchbox", { name: "cloud-search" });
    expect(cloudSearch).toHaveFocus();

    // First Escape returns to local (preserving staged count), second Escape closes
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("searchbox", { name: "cloud-search" })).not.toBeInTheDocument();
    expect(screen.getByText(/Selected:/)).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onCancel).toHaveBeenCalledTimes(1);

    unmount();
    expect(trigger).toHaveFocus();
    trigger.remove();
  });

  it("does not steal focus when user focuses Back-to-local during cold load in MaterialPickerDialog, and Escape during load cancels handoff", async () => {
    const deferred = createDeferred<ReturnType<typeof mockLutCatalog>>();
    registerDomainLoaders({
      cloudCatalog: () => deferred.promise as never,
    });

    const onCancel = vi.fn();
    render(
      <MaterialPickerDialog
        open
        loading={false}
        materials={[
          {
            filename: "bambu-pla-basic.json",
            material_name: "Bambu PLA Basic",
            brand: "Bambu",
            material_type: "PLA",
            color_mode: "4-Color",
            color_count: 4,
            colors: ["#ffffff"],
          } as never,
        ]}
        initialSelected={["bambu-pla-basic.json"]}
        onConfirm={vi.fn()}
        onCancel={onCancel}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: translations.resources_browse_public.zh }));
    const backBtn = screen.getByRole("button", { name: translations.resources_back_to_picker.zh });
    backBtn.focus();
    expect(backBtn).toHaveFocus();

    await act(async () => {
      deferred.resolve(mockLutCatalog());
      await deferred.promise;
    });

    const cloudSearch = await screen.findByRole("searchbox", { name: "cloud-search" });
    expect(cloudSearch).toBeInTheDocument();
    // Focus MUST remain on the Back button the user deliberately focused!
    expect(backBtn).toHaveFocus();

    // Escape returns to local, second Escape calls onCancel
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("searchbox", { name: "cloud-search" })).not.toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  it("focuses cloud searchbox on cold userEvent click AND on hot re-entry in MaterialPickerDialog even when the trigger button DOM node is reused", async () => {
    const user = userEvent.setup();
    const deferred = createDeferred<ReturnType<typeof mockLutCatalog>>();
    registerDomainLoaders({
      cloudCatalog: () => deferred.promise as never,
    });

    render(
      <MaterialPickerDialog
        open
        loading={false}
        materials={[
          {
            filename: "bambu-pla-basic.json",
            material_name: "Bambu PLA Basic",
            brand: "Bambu",
            material_type: "PLA",
            color_mode: "4-Color",
            color_count: 4,
            colors: ["#ffffff"],
          } as never,
        ]}
        initialSelected={["bambu-pla-basic.json"]}
        onConfirm={vi.fn()}
        onCancel={vi.fn()}
      />,
    );

    // Cold click using real userEvent (focuses trigger button, which React reuses as "Back to picker").
    await user.click(screen.getByRole("button", { name: translations.resources_browse_public.zh }));
    await act(async () => {
      deferred.resolve(mockLutCatalog());
      await deferred.promise;
    });

    const firstSearch = await screen.findByRole("searchbox", { name: "cloud-search" });
    expect(firstSearch).toHaveFocus();

    // Return to local, then re-enter already-loaded cloud catalog (hot remount).
    await user.click(screen.getByRole("button", { name: translations.resources_back_to_picker.zh }));
    await user.click(screen.getByRole("button", { name: translations.resources_browse_public.zh }));

    const secondSearch = await screen.findByRole("searchbox", { name: "cloud-search" });
    expect(secondSearch).toHaveFocus();
  });

  it("focuses cloud searchbox on hot re-entry in LutPickerDialog", async () => {
    const user = userEvent.setup();
    registerDomainLoaders({
      cloudCatalog: () => Promise.resolve(mockLutCatalog()) as never,
    });

    render(
      <LutPickerDialog
        open
        brands={[{ value: "bambu", label: "Bambu" }]}
        lutOptions={[{ value: "Bambu Basic", label: "Bambu Basic", brand: "bambu", group: "4-Color" }]}
        selectedBrand="bambu"
        initialSelectedLuts={["Bambu Basic"]}
        onBrandChange={vi.fn()}
        onConfirm={vi.fn()}
        onCancel={vi.fn()}
        onUploadClick={vi.fn()}
        onRefresh={vi.fn()}
        labels={{
          title: "LUT",
          brandLabel: "Brand",
          allGroups: "All",
          upload: "Upload",
          noBrandHint: "No brand",
          noMatchHint: "No match",
          loadingHint: "Loading",
          searchPlaceholder: "Search local",
          selectedCount: "Selected",
          deselectAll: "Clear",
          confirm: "Confirm",
          cancel: "Cancel",
          refreshTooltip: "Refresh",
        }}
      />,
    );

    await user.click(screen.getByRole("button", { name: translations.resources_browse_public.zh }));
    expect(await screen.findByRole("searchbox", { name: "cloud-search" })).toHaveFocus();

    await user.click(screen.getByRole("button", { name: translations.resources_back_to_picker.zh }));
    await user.click(screen.getByRole("button", { name: translations.resources_browse_public.zh }));
    expect(await screen.findByRole("searchbox", { name: "cloud-search" })).toHaveFocus();
  });
});

describe("P2-6: Tutorial anchor detection distinguishes pending chunk from truly missing", () => {
  it("stays searching beyond 800ms while a domain chunk is pending, then enters missing 800ms after chunk settles", async () => {
    let nowMs = 0;
    const rafCallbacks: FrameRequestCallback[] = [];
    vi.spyOn(performance, "now").mockImplementation(() => nowMs);
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
      rafCallbacks.push(cb);
      return rafCallbacks.length;
    });
    vi.spyOn(window, "cancelAnimationFrame").mockImplementation(() => {});

    const flushFrame = (advanceMs: number) => {
      nowMs += advanceMs;
      const pending = rafCallbacks.splice(0);
      act(() => {
        for (const cb of pending) cb(nowMs);
      });
    };

    const deferred = createDeferred<Record<string, never>>();
    registerDomainLoaders({
      converterAdvanced: () => deferred.promise as never,
    });

    // Start a real consumer domain load (simulating cold chunk pending)
    const loadPromise = loadDomain("converterAdvanced");

    const { result } = renderHook(() => useTutorialAnchor("coating-settings"));
    expect(result.current.status).toBe("searching");

    // Advance 1200ms (> 800ms timeout) while chunk is still pending -> MUST stay searching!
    flushFrame(600);
    flushFrame(600);
    expect(result.current.status).toBe("searching");

    // Resolve the chunk (anchor still absent in DOM)
    await act(async () => {
      deferred.resolve({});
      await loadPromise;
    });

    // 400ms after settle -> still searching
    flushFrame(400);
    expect(result.current.status).toBe("searching");

    // 500ms more (total 900ms after settle) -> now truly missing
    flushFrame(500);
    expect(result.current.status).toBe("missing");
  });

  it("does not let an unrelated pending domain (e.g. announcementsData) block a step targeting settingsTools", () => {
    let nowMs = 0;
    const rafCallbacks: FrameRequestCallback[] = [];
    vi.spyOn(performance, "now").mockImplementation(() => nowMs);
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
      rafCallbacks.push(cb);
      return rafCallbacks.length;
    });
    vi.spyOn(window, "cancelAnimationFrame").mockImplementation(() => {});

    const flushFrame = (advanceMs: number) => {
      nowMs += advanceMs;
      const pending = rafCallbacks.splice(0);
      act(() => {
        for (const cb of pending) cb(nowMs);
      });
    };

    const unrelatedDeferred = createDeferred<Record<string, never>>();
    registerDomainLoaders({
      announcementsData: () => unrelatedDeferred.promise as never,
    });
    void loadDomain("announcementsData");

    const { result } = renderHook(() =>
      useTutorialAnchor("device-settings", "settingsTools"),
    );
    expect(result.current.status).toBe("searching");

    // 900ms later, announcementsData is STILL pending, but settingsTools is NOT -> must be missing!
    flushFrame(900);
    expect(result.current.status).toBe("missing");
  });
});

describe("P2-7: WidgetPanel skips placeholder height writeback and measures once real content commits", () => {
  it("preserves stored expandedHeight while lazy placeholder is mounted and updates after real content loads", async () => {
    useWidgetStore.setState((state) => ({
      ...state,
      widgets: {
        ...state.widgets,
        "model-surface-settings": {
          ...state.widgets["model-surface-settings"],
          visible: true,
          collapsed: false,
          expandedHeight: 400,
        },
      },
    }));

    const scrollHeightSpy = vi
      .spyOn(HTMLElement.prototype, "scrollHeight", "get")
      .mockReturnValue(80);

    const pending = new Promise<never>(() => {});
    function SuspendingWidget(): null {
      throw pending;
    }

    const { rerender } = render(
      <WidgetPanel
        widgetId="model-surface-settings"
        titleKey="widget_model_surface"
        dockOffsetX={0}
        width={300}
      >
        <LazyDomainBoundary domain="converterAdvanced" resetKey="model-surface-settings" variant="widget">
          <SuspendingWidget />
        </LazyDomainBoundary>
      </WidgetPanel>,
    );

    // Placeholder is mounted (scrollHeight = 80), store height MUST stay 400!
    expect(useWidgetStore.getState().widgets["model-surface-settings"].expandedHeight).toBe(400);

    // Now real content commits with scrollHeight = 325
    scrollHeightSpy.mockReturnValue(325);
    rerender(
      <WidgetPanel
        widgetId="model-surface-settings"
        titleKey="widget_model_surface"
        dockOffsetX={0}
        width={300}
      >
        <LazyDomainBoundary domain="converterAdvanced" resetKey="model-surface-settings" variant="widget">
          <div data-testid="real-widget-content">Real Content</div>
        </LazyDomainBoundary>
      </WidgetPanel>,
    );

    await waitFor(() => {
      expect(useWidgetStore.getState().widgets["model-surface-settings"].expandedHeight).toBe(
        COLLAPSED_HEIGHT + 325,
      );
    });
  });

  it("also skips expandedHeight writeback while widget error placeholder is mounted, then updates after retry succeeds", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    useWidgetStore.setState((state) => ({
      ...state,
      widgets: {
        ...state.widgets,
        "model-surface-settings": {
          ...state.widgets["model-surface-settings"],
          visible: true,
          collapsed: false,
          expandedHeight: 400,
        },
      },
    }));

    let attempts = 0;
    registerDomainLoaders({
      converterAdvanced: () => {
        attempts += 1;
        if (attempts === 1) {
          return Promise.reject(new Error("503 widget error"));
        }
        return Promise.resolve({
          ModelSurfaceSettingsWidgetContent: () => (
            <div data-testid="widget-real-after-error">Loaded</div>
          ),
        } as never);
      },
    });
    const LazyWidget = createDomainLazy(
      "converterAdvanced",
      "ErrorHeightWidget",
      (m) => m.ModelSurfaceSettingsWidgetContent,
    );

    const scrollHeightSpy = vi
      .spyOn(HTMLElement.prototype, "scrollHeight", "get")
      .mockReturnValue(102);

    render(
      <WidgetPanel
        widgetId="model-surface-settings"
        titleKey="widget_model_surface"
        dockOffsetX={0}
        width={300}
      >
        <LazyDomainBoundary
          domain="converterAdvanced"
          resetKey="model-surface-settings"
          variant="widget"
        >
          <LazyWidget />
        </LazyDomainBoundary>
      </WidgetPanel>,
    );

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    // Wait past debounce window -> error placeholder MUST NOT overwrite 400 with 102 + 40!
    await new Promise((res) => setTimeout(res, 150));
    expect(useWidgetStore.getState().widgets["model-surface-settings"].expandedHeight).toBe(400);

    // Retry and resolve real content with height 325
    scrollHeightSpy.mockReturnValue(325);
    fireEvent.click(screen.getByRole("button", { name: translations.resources_retry.zh }));
    expect(await screen.findByTestId("widget-real-after-error")).toBeInTheDocument();

    await waitFor(() => {
      expect(useWidgetStore.getState().widgets["model-surface-settings"].expandedHeight).toBe(
        COLLAPSED_HEIGHT + 325,
      );
    });
  });
});

describe("R4 P2-1: Single Escape on first-run announcement never skips mandatory tutorial welcome", () => {
  afterEach(() => {
    useTutorialStore.setState({ phase: "idle", stepIndex: 0, trigger: "auto", startedAtMs: null, autoOfferAbortedOnLoadError: false });
    window.localStorage.clear();
  });

  it("closes AnnouncementDialog on single Escape while preserving TutorialWelcomeDialog, and keeps AboutDialog Escape cancel working", async () => {
    window.localStorage.clear();
    useTutorialStore.setState({ phase: "idle", stepIndex: 0, trigger: "auto", startedAtMs: null, autoOfferAbortedOnLoadError: false });

    const deferredSettingsTools = createDeferred<Record<string, unknown>>();
    registerDomainLoaders({
      settingsTools: () => deferredSettingsTools.promise as never,
    });

    function FirstRunHarness() {
      const [announcementOpen, setAnnouncementOpen] = useState(true);
      return (
        <>
          <AnnouncementDialog
            open={announcementOpen}
            entry={{
              version: "2026-12-19",
              title: { zh: "版本更新", en: "Release notes" },
              sections: [
                {
                  category: { zh: "改进", en: "Improvements" },
                  items: [{ zh: "优化加载速度", en: "Faster startup" }],
                },
              ],
            }}
            onClose={() => setAnnouncementOpen(false)}
            onDismissVersion={() => setAnnouncementOpen(false)}
          />
          <TutorialHost canAutoOffer={!announcementOpen} />
        </>
      );
    }

    const { unmount: unmountFirstRun } = render(<FirstRunHarness />);
    expect(screen.getByRole("dialog", { name: translations.announcement_title.zh })).toBeInTheDocument();
    expect(useTutorialStore.getState().phase).toBe("idle");

    // Press Escape ONCE on document — must close AnnouncementDialog, MUST NOT abort TutorialWelcomeDialog.
    fireEvent.keyDown(document, { key: "Escape", bubbles: true, cancelable: true });

    await waitFor(() => {
      expect(screen.queryByRole("dialog", { name: translations.announcement_title.zh })).not.toBeInTheDocument();
      expect(useTutorialStore.getState().phase).toBe("welcome");
    });

    // Even pressing Escape again while mandatory welcome is loading must NOT abort it.
    fireEvent.keyDown(window, { key: "Escape", bubbles: true, cancelable: true });
    expect(useTutorialStore.getState().phase).toBe("welcome");

    // Resolve settingsTools -> mandatory welcome dialog renders!
    const actualWelcome = (await import("../components/tutorial/TutorialWelcomeDialog")).default;
    await act(async () => {
      deferredSettingsTools.resolve({
        TutorialWelcomeDialog: actualWelcome,
      });
      await Promise.resolve();
    });

    expect(await screen.findByTestId("tutorial-welcome-dialog")).toBeInTheDocument();
    unmountFirstRun();

    // Separately verify AboutDialog (default dismissOnEscape=true) still cancels on Escape while pending.
    const onDismissAbout = vi.fn();
    const deferredAbout = createDeferred<{ default: () => null }>();
    registerDomainLoaders({
      aboutDialog: () => deferredAbout.promise as never,
    });
    const LazyPendingAbout = createDomainLazy("aboutDialog", "PendingAbout", (m) => m.default);

    render(
      <LazyDomainBoundary
        domain="aboutDialog"
        resetKey="about"
        variant="overlay"
        onDismiss={onDismissAbout}
      >
        <LazyPendingAbout page="about" onNavigate={vi.fn()} onClose={onDismissAbout} />
      </LazyDomainBoundary>,
    );

    fireEvent.keyDown(window, { key: "Escape", bubbles: true, cancelable: true });
    expect(onDismissAbout).toHaveBeenCalledTimes(1);
  });
});

describe("R4 P2-2: Manual tutorial suppresses late-arriving announcement (zero dual modal)", () => {
  afterEach(() => {
    useTutorialStore.setState({ phase: "idle", stepIndex: 0, trigger: "auto", startedAtMs: null, autoOfferAbortedOnLoadError: false });
    window.localStorage.clear();
  });

  it("never renders AnnouncementDialog while a manual tutorial is active and shows it only after tutorial returns to idle", async () => {
    useTutorialStore.setState({ phase: "idle", stepIndex: 0, trigger: "auto", startedAtMs: null, autoOfferAbortedOnLoadError: false });

    function SerialModalHarness() {
      const tutorialActive = useTutorialStore((s) => s.phase !== "idle");
      const [announcementReady, setAnnouncementReady] = useState(false);
      const [announcementVisible, setAnnouncementVisible] = useState(true);
      const announcementOpen = !tutorialActive && announcementReady && announcementVisible;

      return (
        <div>
          <button
            type="button"
            onClick={() => useTutorialStore.getState().startTour("manual")}
          >
            start-manual-tutorial
          </button>
          <button
            type="button"
            onClick={() => setAnnouncementReady(true)}
          >
            resolve-announcement
          </button>
          <button
            type="button"
            onClick={() => useTutorialStore.getState().skip("skip_button")}
          >
            exit-tutorial
          </button>
          {tutorialActive && (
            <div role="dialog" aria-modal="true" data-testid="manual-tutorial-dialog">
              Manual Tutorial
            </div>
          )}
          <AnnouncementDialog
            open={announcementOpen}
            entry={{
              version: "2026-12-19",
              title: { zh: "版本更新", en: "Release notes" },
              sections: [
                {
                  category: { zh: "改进", en: "Improvements" },
                  items: [{ zh: "优化加载速度", en: "Faster startup" }],
                },
              ],
            }}
            onClose={() => setAnnouncementVisible(false)}
            onDismissVersion={() => setAnnouncementVisible(false)}
          />
        </div>
      );
    }

    let maxSimultaneousDialogs = 0;
    const observer = new MutationObserver(() => {
      const count = document.querySelectorAll('[role="dialog"]').length;
      if (count > maxSimultaneousDialogs) maxSimultaneousDialogs = count;
    });
    observer.observe(document.body, { childList: true, subtree: true });

    try {
      render(<SerialModalHarness />);

      // User starts manual tutorial while announcement data is still pending.
      fireEvent.click(screen.getByText("start-manual-tutorial"));
      expect(screen.getByTestId("manual-tutorial-dialog")).toBeInTheDocument();

      // Announcement arrives while manual tutorial is active -> MUST stay suppressed.
      fireEvent.click(screen.getByText("resolve-announcement"));
      expect(screen.queryByRole("dialog", { name: translations.announcement_title.zh })).not.toBeInTheDocument();
      expect(document.querySelectorAll('[role="dialog"]').length).toBe(1);

      // Once manual tutorial exits -> announcement opens cleanly in serial.
      fireEvent.click(screen.getByText("exit-tutorial"));
      expect(await screen.findByRole("dialog", { name: translations.announcement_title.zh })).toBeInTheDocument();
      expect(document.querySelectorAll('[role="dialog"]').length).toBe(1);
      expect(maxSimultaneousDialogs).toBe(1);
    } finally {
      observer.disconnect();
    }
  });

  it("keeps mandatory first-run welcome pending overlay non-dismissible while preserving error recovery", async () => {
    const onDismiss = vi.fn();
    const pending = new Promise<never>(() => {});
    function SuspendingWelcome(): null {
      throw pending;
    }
    function FailingWelcome(): null {
      throw new Error("ChunkLoadError: failed to fetch settingsTools");
    }

    const consoleErrorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      const { rerender } = render(
        <LazyDomainBoundary
          domain="settingsTools"
          resetKey="tutorial-welcome"
          variant="overlay"
          errorLabel="tutorial_load_failed"
          dismissLabel="tutorial_exit_restore"
          dismissOnEscape={false}
          dismissibleWhilePending={false}
          onDismiss={onDismiss}
          fallback={<span>loading-welcome</span>}
        >
          <SuspendingWelcome />
        </LazyDomainBoundary>,
      );

      const pendingOverlay = screen.getByTestId("lazy-overlay-pending");
      expect(pendingOverlay).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "tutorial_exit_restore" })).not.toBeInTheDocument();

      // Clicking the backdrop or pressing Escape must NOT dismiss the mandatory pending overlay.
      fireEvent.click(pendingOverlay);
      fireEvent.keyDown(window, { key: "Escape" });
      expect(onDismiss).not.toHaveBeenCalled();

      // If the chunk actually fails to load, the error shell MUST still expose the recoverable exit action.
      rerender(
        <LazyDomainBoundary
          domain="settingsTools"
          resetKey="tutorial-welcome-failed"
          variant="overlay"
          errorLabel="tutorial_load_failed"
          dismissLabel="tutorial_exit_restore"
          dismissOnEscape={false}
          dismissibleWhilePending={false}
          onDismiss={onDismiss}
          fallback={<span>loading-welcome</span>}
        >
          <FailingWelcome />
        </LazyDomainBoundary>,
      );

      const exitButton = await screen.findByRole("button", { name: "tutorial_exit_restore" });
      fireEvent.click(exitButton);
      expect(onDismiss).toHaveBeenCalledTimes(1);
    } finally {
      consoleErrorSpy.mockRestore();
    }
  });
});

describe("R5 P2-3: loaderRegistry generation guard drops stale out-of-order settlements", () => {
  it("ignores stale generation A resolve when generation B is still loading and resolves with generation B", async () => {
    const deferredA = createDeferred<{ version: string }>();
    const deferredB = createDeferred<{ version: string }>();
    let call = 0;

    registerDomainLoaders({
      workshop: () => {
        call += 1;
        return (call === 1 ? deferredA.promise : deferredB.promise) as never;
      },
    });

    const pA = loadDomain("workshop");
    expect(getDomainSnapshot("workshop")).toMatchObject({
      status: "loading",
      generation: 0,
    });

    // Retry bumps generation to 1 and starts generation B.
    retryDomain("workshop");
    const pB = loadDomain("workshop");
    expect(getDomainSnapshot("workshop")).toMatchObject({
      status: "loading",
      generation: 1,
    });

    // Stale Promise A resolves FIRST -> MUST be discarded so generation B stays loading!
    deferredA.resolve({ version: "stale-A" });
    await pA;
    expect(getDomainSnapshot("workshop")).toMatchObject({
      status: "loading",
      generation: 1,
    });

    // Generation B resolves -> registry commits B, not A.
    deferredB.resolve({ version: "fresh-B" });
    await pB;
    expect(getDomainSnapshot("workshop")).toMatchObject({
      status: "loaded",
      generation: 1,
    });
    const cached = await loadDomain("workshop");
    expect(cached).toEqual({ version: "fresh-B" });
  });

  it("preserves generation B error when stale generation A resolves first and B rejects", async () => {
    const deferredA = createDeferred<{ version: string }>();
    const deferredB = createDeferred<{ version: string }>();
    let call = 0;

    registerDomainLoaders({
      workshop: () => {
        call += 1;
        return (call === 1 ? deferredA.promise : deferredB.promise) as never;
      },
    });

    const pA = loadDomain("workshop");
    retryDomain("workshop");
    const pB = loadDomain("workshop");

    deferredA.resolve({ version: "stale-A" });
    await pA;
    expect(getDomainSnapshot("workshop").status).toBe("loading");

    deferredB.reject(new Error("503 generation B"));
    await expect(pB).rejects.toThrow("503 generation B");
    expect(getDomainSnapshot("workshop")).toMatchObject({
      status: "error",
      generation: 1,
    });
  });
});
