import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../../analytics/umami", () => ({ trackLuminaEvent: vi.fn() }));
vi.mock("../TutorialTour", () => ({
  default: () => <div data-testid="tutorial-tour-stub" />,
}));

import { translations } from "../../../i18n/translations";
import { useTutorialStore } from "../../../stores/tutorialStore";
import { useWidgetStore } from "../../../stores/widgetStore";
import {
  readTutorialProgress,
  TUTORIAL_WORKSPACE_STORAGE_KEY,
} from "../../../utils/tutorialProgress";
import {
  loadDomain,
  registerDomainLoaders,
  resetDomainRegistryForTests,
} from "../../../domains/loaderRegistry";
import { DEFAULT_DOMAIN_LOADERS } from "../../../domains/defaultLoaders";
import { LazyDomainBoundary } from "../../LazyDomainBoundary";
import { LazySettingsPanel } from "../../lazyDomains";
import { TutorialHost } from "../TutorialHost";

// setupTests.ts renders the Chinese copy for every t() call.
const zh = (key: string) => translations[key].zh;

describe("TutorialHost", () => {
  beforeAll(async () => {
    // Pre-warm the settingsTools module transform cache once so the first
    // lazy mount does not pay a >1s cold Vite transform tax inside findByTestId.
    await loadDomain("settingsTools");
    resetDomainRegistryForTests({ keepLoaders: true });
  });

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
    cleanup();
    resetDomainRegistryForTests();
    registerDomainLoaders(DEFAULT_DOMAIN_LOADERS);
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("restores the workspace left by a tour interrupted by a reload", () => {
    useWidgetStore.setState({ activeTab: "converter", activeConverterSubTab: "core" });
    localStorage.setItem(
      TUTORIAL_WORKSPACE_STORAGE_KEY,
      JSON.stringify({ activeTab: "settings", activeConverterSubTab: "core", openedWidgets: {} }),
    );

    render(<TutorialHost canAutoOffer={false} />);

    expect(useWidgetStore.getState().activeTab).toBe("settings");
    expect(localStorage.getItem(TUTORIAL_WORKSPACE_STORAGE_KEY)).toBeNull();
  });

  it("waits until other dialogs are gone before offering", async () => {
    const { rerender } = render(<TutorialHost canAutoOffer={false} />);
    expect(screen.queryByTestId("tutorial-welcome-dialog")).not.toBeInTheDocument();

    rerender(<TutorialHost canAutoOffer />);
    expect(await screen.findByTestId("tutorial-welcome-dialog")).toBeInTheDocument();
  });

  it("starts the tour from the welcome dialog", async () => {
    render(<TutorialHost canAutoOffer />);

    fireEvent.click(await screen.findByText(zh("tutorial_welcome_start")));

    expect(useTutorialStore.getState()).toMatchObject({ phase: "touring", trigger: "auto" });
    expect(await screen.findByTestId("tutorial-tour-stub")).toBeInTheDocument();
  });

  it("hides skip and close controls and ignores backdrop clicks on first run", async () => {
    render(<TutorialHost canAutoOffer />);

    expect(await screen.findByTestId("tutorial-welcome-dialog")).toBeInTheDocument();
    expect(screen.queryByText(zh("tutorial_welcome_skip"))).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: zh("tutorial_welcome_close") })).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId("tutorial-welcome-backdrop"));

    expect(screen.getByTestId("tutorial-welcome-dialog")).toBeInTheDocument();
    expect(useTutorialStore.getState().phase).toBe("welcome");
    expect(readTutorialProgress()).toBeNull();
  });

  it("ignores 1-4 Escape presses, held repeats, timeouts, and interrupted sequences without hints", async () => {
    render(<TutorialHost canAutoOffer />);
    await screen.findByTestId("tutorial-welcome-dialog");
    vi.useFakeTimers();

    // 1-4 independent Escape presses do not close and do not reveal any skip hint.
    for (let i = 0; i < 4; i += 1) {
      fireEvent.keyDown(window, { key: "Escape" });
      vi.advanceTimersByTime(150);
    }
    expect(screen.getByTestId("tutorial-welcome-dialog")).toBeInTheDocument();
    expect(screen.queryByTestId("tutorial-escape-skip-tip")).not.toBeInTheDocument();
    expect(screen.getByTestId("tutorial-welcome-dialog").textContent).not.toContain("Esc");

    // Held Escape (repeat: true) never advances the count.
    for (let i = 0; i < 5; i += 1) {
      fireEvent.keyDown(window, { key: "Escape", repeat: true });
      vi.advanceTimersByTime(50);
    }
    expect(screen.getByTestId("tutorial-welcome-dialog")).toBeInTheDocument();

    // Waiting beyond the window resets the counter.
    vi.advanceTimersByTime(1500);
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.getByTestId("tutorial-welcome-dialog")).toBeInTheDocument();

    // Another non-modifier key resets the counter.
    for (let i = 0; i < 3; i += 1) {
      vi.advanceTimersByTime(100);
      fireEvent.keyDown(window, { key: "Escape" });
    }
    fireEvent.keyDown(window, { key: "a" });
    vi.advanceTimersByTime(100);
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.getByTestId("tutorial-welcome-dialog")).toBeInTheDocument();
  });

  it("closes mandatory welcome on 5 consecutive Escape presses and persists completion", async () => {
    const first = render(<TutorialHost canAutoOffer />);
    await screen.findByTestId("tutorial-welcome-dialog");
    vi.useFakeTimers();

    for (let i = 0; i < 5; i += 1) {
      fireEvent.keyDown(window, { key: "Escape" });
      vi.advanceTimersByTime(150);
    }

    expect(screen.queryByTestId("tutorial-welcome-dialog")).not.toBeInTheDocument();
    expect(useTutorialStore.getState().phase).toBe("idle");
    expect(readTutorialProgress()?.outcome).toBe("completed");
    first.unmount();

    // Subsequent launches do not pop up the welcome dialog again.
    render(<TutorialHost canAutoOffer />);
    expect(screen.queryByTestId("tutorial-welcome-dialog")).not.toBeInTheDocument();
  });

  it("focuses Start and keeps Tab inside the welcome dialog", async () => {
    const outside = document.createElement("button");
    outside.textContent = "background";
    document.body.appendChild(outside);
    render(<TutorialHost canAutoOffer />);

    const start = (await screen.findByText(zh("tutorial_welcome_start"))).closest("button");
    expect(start).toHaveFocus();

    outside.focus();
    fireEvent.keyDown(document, { key: "Tab" });
    const dialog = screen.getByTestId("tutorial-welcome-dialog");
    expect(dialog.contains(document.activeElement)).toBe(true);

    start?.focus();
    fireEvent.keyDown(document, { key: "Tab" });
    expect(dialog.contains(document.activeElement)).toBe(true);
    outside.remove();
  });

  it("lets the welcome text scroll so the actions stay reachable", async () => {
    render(<TutorialHost canAutoOffer />);
    expect(await screen.findByTestId("tutorial-welcome-dialog")).toHaveClass("max-h-[calc(100dvh-32px)]");
    const body = screen.getByTestId("tutorial-welcome-body");
    expect(body).toHaveClass("overflow-y-auto", "min-h-0");
    expect(body.contains(screen.getByText(zh("tutorial_welcome_start")))).toBe(false);
  });

  it("isolates first-run welcome chunk failure, keeps app shell mounted, retries, and exits without marking completed", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    let attempts = 0;
    registerDomainLoaders({
      settingsTools: () => {
        attempts += 1;
        if (attempts === 1) {
          return Promise.reject(new Error("settingsTools chunk failed"));
        }
        return DEFAULT_DOMAIN_LOADERS.settingsTools();
      },
    });

    render(
      <div>
        <header data-testid="app-header-shell">Lumina Header</header>
        <TutorialHost canAutoOffer />
      </div>,
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(zh("tutorial_load_failed"));
    expect(screen.getByTestId("app-header-shell")).toBeInTheDocument();
    expect(readTutorialProgress()).toBeNull();

    // Retry recovers and mounts welcome dialog
    fireEvent.click(screen.getByRole("button", { name: zh("resources_retry") }));
    expect(await screen.findByTestId("tutorial-welcome-dialog")).toBeInTheDocument();
    expect(attempts).toBe(2);
  });

  it("isolates manual startTour + simultaneous settings failure and restores workspace on exit without marking completed", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    useWidgetStore.setState({ activeTab: "converter", activeConverterSubTab: "core" });

    registerDomainLoaders({
      settingsTools: () => Promise.reject(new Error("settingsTools offline")),
    });

    render(
      <div>
        <header data-testid="app-header-shell">Lumina Header</header>
        <main>
          <LazyDomainBoundary domain="settingsTools" resetKey="settings" variant="panel">
            <LazySettingsPanel />
          </LazyDomainBoundary>
        </main>
        <TutorialHost canAutoOffer={false} />
      </div>,
    );

    useTutorialStore.getState().startTour("manual");

    const exitBtn = await screen.findByRole("button", { name: zh("tutorial_exit_restore") });
    expect(screen.getByTestId("app-header-shell")).toBeInTheDocument();
    expect(useTutorialStore.getState().phase).toBe("touring");

    fireEvent.click(exitBtn);

    expect(useTutorialStore.getState().phase).toBe("idle");
    expect(useWidgetStore.getState().activeTab).toBe("converter");
    expect(readTutorialProgress()).toBeNull();
  });
});
