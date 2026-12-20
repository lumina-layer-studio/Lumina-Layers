import { useState } from "react";
import { describe, it, expect, vi, afterEach, beforeEach } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { I18nProvider } from "../i18n/context";
import { LazyDomainBoundary } from "../components/LazyDomainBoundary";
import { translations } from "../i18n/translations";
import {
  createDomainLazy,
  registerDomainLoaders,
  resetDomainRegistryForTests,
} from "../domains/loaderRegistry";
import { DEFAULT_DOMAIN_LOADERS } from "../domains/defaultLoaders";

function renderWithI18n(ui: React.ReactElement) {
  return render(<I18nProvider>{ui}</I18nProvider>);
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

describe("LazyDomainBoundary & domain loader registry", () => {
  it("rebuilds React.lazy on Retry after real async rejection and succeeds on the 2nd attempt", async () => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    let attempts = 0;

    registerDomainLoaders({
      workshop: () => {
        attempts += 1;
        if (attempts === 1) {
          return Promise.reject(new Error("Failed to fetch dynamically imported module"));
        }
        return Promise.resolve({
          WorkshopPanel: () => <div data-testid="workshop-recovered">Workshop Ready</div>,
        } as never);
      },
    });

    const LazyTestWorkshop = createDomainLazy(
      "workshop",
      "TestWorkshop",
      (m) => m.WorkshopPanel,
    );

    renderWithI18n(
      <LazyDomainBoundary domain="workshop" resetKey="workshop">
        <LazyTestWorkshop />
      </LazyDomainBoundary>,
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(
      translations.resource_feedback_load_failed.zh,
    );
    expect(attempts).toBe(1);
    expect(consoleError).toHaveBeenCalled();
    // Stale chunk error message triggers reload-version action
    expect(
      screen.getByRole("button", { name: translations.lazy_domain_reload_app.zh }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: translations.resources_retry.zh }));

    expect(await screen.findByTestId("workshop-recovered")).toHaveTextContent("Workshop Ready");
    expect(attempts).toBe(2);
  });

  it("handles repeated failures without infinite loops and exposes reload action", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    let attempts = 0;

    registerDomainLoaders({
      workshop: () => {
        attempts += 1;
        return Promise.reject(new Error("network offline"));
      },
    });

    const LazyTestWorkshop = createDomainLazy(
      "workshop",
      "TestWorkshopRepeat",
      (m) => m.WorkshopPanel,
    );

    renderWithI18n(
      <LazyDomainBoundary domain="workshop" resetKey="workshop">
        <LazyTestWorkshop />
      </LazyDomainBoundary>,
    );

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(attempts).toBe(1);

    fireEvent.click(screen.getByRole("button", { name: translations.resources_retry.zh }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(attempts).toBe(2);
    expect(
      screen.getByRole("button", { name: translations.lazy_domain_reload_app.zh }),
    ).toBeInTheDocument();
  });

  it("recovers automatically when leaving a failed domain and returning later", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    let attempts = 0;

    registerDomainLoaders({
      lut: () => {
        attempts += 1;
        if (attempts === 1) {
          return Promise.reject(new Error("temporary 503"));
        }
        return Promise.resolve({
          LutLibraryPanel: () => <div data-testid="lut-recovered">LUT Ready</div>,
        } as never);
      },
    });

    const LazyTestLut = createDomainLazy("lut", "TestLutReturn", (m) => m.LutLibraryPanel);

    const { rerender } = renderWithI18n(
      <LazyDomainBoundary domain="lut" resetKey="lut-library">
        <LazyTestLut />
      </LazyDomainBoundary>,
    );

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(attempts).toBe(1);

    // Leave to another tab
    rerender(
      <I18nProvider>
        <LazyDomainBoundary domain="materials" resetKey="material-library">
          <div data-testid="other-tab">Other</div>
        </LazyDomainBoundary>
      </I18nProvider>,
    );
    expect(screen.getByTestId("other-tab")).toBeInTheDocument();

    // Return to failed domain — should automatically rebuild lazy wrapper and succeed
    rerender(
      <I18nProvider>
        <LazyDomainBoundary domain="lut" resetKey="lut-library">
          <LazyTestLut />
        </LazyDomainBoundary>
      </I18nProvider>,
    );

    expect(await screen.findByTestId("lut-recovered")).toBeInTheDocument();
    expect(attempts).toBe(2);
  });

  it("deduplicates concurrent loads and recovers multiple consumers of the same domain", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    let attempts = 0;

    registerDomainLoaders({
      calibration: () => {
        attempts += 1;
        if (attempts === 1) {
          return Promise.reject(new Error("calibration chunk failed"));
        }
        return Promise.resolve({
          ExtractorPanel: () => <div data-testid="extractor-panel-ok">Panel</div>,
          ExtractorCanvas: () => <div data-testid="extractor-canvas-ok">Canvas</div>,
        } as never);
      },
    });

    const LazyA = createDomainLazy("calibration", "MultiA", (m) => m.ExtractorPanel);
    const LazyB = createDomainLazy("calibration", "MultiB", (m) => m.ExtractorCanvas);

    renderWithI18n(
      <LazyDomainBoundary domain="calibration" resetKey="extractor">
        <LazyA />
        <LazyB />
      </LazyDomainBoundary>,
    );

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    // Both consumers shared a single in-flight domain request
    expect(attempts).toBe(1);

    fireEvent.click(screen.getByRole("button", { name: translations.resources_retry.zh }));

    expect(await screen.findByTestId("extractor-panel-ok")).toBeInTheDocument();
    expect(screen.getByTestId("extractor-canvas-ok")).toBeInTheDocument();
    // Retry also deduplicated to a single request across both consumers
    expect(attempts).toBe(2);
  });

  it("preserves component identity and internal state across normal re-renders", async () => {
    registerDomainLoaders({
      workshop: () =>
        Promise.resolve({
          WorkshopPanel: function StatefulWorkshop() {
            const [count, setCount] = useState(0);
            return (
              <button type="button" data-testid="counter-btn" onClick={() => setCount((c) => c + 1)}>
                count:{count}
              </button>
            );
          },
        } as never),
    });

    const LazyStateful = createDomainLazy("workshop", "StatefulWorkshop", (m) => m.WorkshopPanel);

    function Wrapper({ tick }: { tick: number }) {
      return (
        <div data-tick={tick}>
          <LazyDomainBoundary domain="workshop" resetKey="workshop">
            <LazyStateful />
          </LazyDomainBoundary>
        </div>
      );
    }

    const { rerender } = renderWithI18n(<Wrapper tick={1} />);
    const btn = await screen.findByTestId("counter-btn");
    fireEvent.click(btn);
    expect(btn).toHaveTextContent("count:1");

    rerender(
      <I18nProvider>
        <Wrapper tick={2} />
      </I18nProvider>,
    );
    expect(screen.getByTestId("counter-btn")).toHaveTextContent("count:1");
  });

  it("renders an explicit recoverable overlay dialog (never null) and handles Escape + dismiss", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const onDismiss = vi.fn();

    registerDomainLoaders({
      announcementDialog: () => Promise.reject(new Error("overlay chunk failed")),
    });

    const LazyOverlay = createDomainLazy(
      "announcementDialog",
      "TestOverlay",
      (m) => m.default,
    );

    renderWithI18n(
      <LazyDomainBoundary
        domain="announcementDialog"
        resetKey="announcement"
        variant="overlay"
        onDismiss={onDismiss}
      >
        <LazyOverlay
          open
          entries={[]}
          entry={null}
          onClose={onDismiss}
          onDismissVersion={onDismiss}
        />
      </LazyDomainBoundary>,
    );

    expect(await screen.findByTestId("lazy-overlay-error")).toBeInTheDocument();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(
      translations.resource_feedback_load_failed.zh,
    );

    fireEvent.keyDown(window, { key: "Escape" });
    expect(onDismiss).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: translations.common_close.zh }));
    expect(onDismiss).toHaveBeenCalledTimes(2);
  });

  it("dismisses a suspended overlay immediately on Escape before the chunk resolves", () => {
    const onDismiss = vi.fn();
    const pending = new Promise<never>(() => {});
    function SuspendingOverlay(): null {
      throw pending;
    }

    renderWithI18n(
      <LazyDomainBoundary variant="overlay" onDismiss={onDismiss}>
        <SuspendingOverlay />
      </LazyDomainBoundary>,
    );

    fireEvent.keyDown(window, { key: "Escape" });
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });

  it("distinguishes 3D chunk load errors from 3D render errors in canvas3d variant", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    let stage: "reject-chunk" | "throw-render" | "ok" = "reject-chunk";

    registerDomainLoaders({
      converter3d: () => {
        if (stage === "reject-chunk") {
          return Promise.reject(new Error("3d chunk 404"));
        }
        return Promise.resolve({
          Scene3D: function MockScene() {
            if (stage === "throw-render") {
              throw new Error("WebGL context lost");
            }
            return <div data-testid="scene-3d-ok">3D Ready</div>;
          },
        } as never);
      },
    });

    const LazyMock3D = createDomainLazy("converter3d", "TestScene3D", (m) => m.Scene3D);

    renderWithI18n(
      <LazyDomainBoundary
        domain="converter3d"
        resetKey="converter"
        variant="canvas3d"
        errorLabel={translations.lazy_domain_3d_load_failed.zh}
        renderErrorLabel={translations.app_3d_scene_error.zh}
      >
        <LazyMock3D />
      </LazyDomainBoundary>,
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(
      translations.lazy_domain_3d_load_failed.zh,
    );

    stage = "throw-render";
    fireEvent.click(screen.getByRole("button", { name: translations.resources_retry.zh }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      translations.app_3d_scene_error.zh,
    );

    stage = "ok";
    fireEvent.click(screen.getByRole("button", { name: translations.resources_retry.zh }));
    expect(await screen.findByTestId("scene-3d-ok")).toBeInTheDocument();
  });

  it("delays the loading indicator to prevent flicker on fast transitions", () => {
    vi.useFakeTimers();
    const pending = new Promise<never>(() => {});
    function SuspendingPanel(): null {
      throw pending;
    }

    renderWithI18n(
      <LazyDomainBoundary resetKey="slow-tab">
        <SuspendingPanel />
      </LazyDomainBoundary>,
    );

    const status = screen.getByRole("status");
    expect(status).not.toHaveTextContent(translations.common_loading.zh);

    act(() => {
      vi.advanceTimersByTime(160);
    });

    expect(status).toHaveTextContent(translations.common_loading.zh);
  });

  it("recovers ALL sibling independent boundaries of the same domain on a single retry", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    let attempts = 0;

    registerDomainLoaders({
      converterAdvanced: () => {
        attempts += 1;
        if (attempts === 1) {
          return Promise.reject(new Error("503 converterAdvanced"));
        }
        return Promise.resolve({
          ReliefSettingsWidgetContent: () => <div data-testid="adv-1">Relief</div>,
          OutlineSettingsWidgetContent: () => <div data-testid="adv-2">Outline</div>,
          CoatingSettingsWidgetContent: () => <div data-testid="adv-3">Coating</div>,
        } as never);
      },
    });

    const Lazy1 = createDomainLazy("converterAdvanced", "Sibling1", (m) => m.ReliefSettingsWidgetContent);
    const Lazy2 = createDomainLazy("converterAdvanced", "Sibling2", (m) => m.OutlineSettingsWidgetContent);
    const Lazy3 = createDomainLazy("converterAdvanced", "Sibling3", (m) => m.CoatingSettingsWidgetContent);

    renderWithI18n(
      <>
        <LazyDomainBoundary domain="converterAdvanced" resetKey="w1" variant="widget">
          <Lazy1 />
        </LazyDomainBoundary>
        <LazyDomainBoundary domain="converterAdvanced" resetKey="w2" variant="widget">
          <Lazy2 />
        </LazyDomainBoundary>
        <LazyDomainBoundary domain="converterAdvanced" resetKey="w3" variant="widget">
          <Lazy3 />
        </LazyDomainBoundary>
      </>,
    );

    const alerts = await screen.findAllByRole("alert");
    expect(alerts).toHaveLength(3);
    expect(attempts).toBe(1);

    // Clicking Retry on ONLY the first boundary recovers all 3 siblings in one request.
    const retryButtons = screen.getAllByRole("button", { name: translations.resources_retry.zh });
    fireEvent.click(retryButtons[0]);

    expect(await screen.findByTestId("adv-1")).toBeInTheDocument();
    expect(await screen.findByTestId("adv-2")).toBeInTheDocument();
    expect(await screen.findByTestId("adv-3")).toBeInTheDocument();
    expect(screen.queryAllByRole("alert")).toHaveLength(0);
    expect(attempts).toBe(2);
  });

  it("recovers when a domain rejects AFTER its consumer unmounted and then remounts later", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    let attempts = 0;
    let rejectFirst!: (err: Error) => void;

    registerDomainLoaders({
      lut: () => {
        attempts += 1;
        if (attempts === 1) {
          return new Promise((_res, rej) => {
            rejectFirst = rej;
          }) as never;
        }
        return Promise.resolve({
          LutLibraryPanel: () => <div data-testid="lut-late-reject-ok">LUT Recovered</div>,
        } as never);
      },
    });

    const LazyLut = createDomainLazy("lut", "LateRejectLut", (m) => m.LutLibraryPanel);

    const { rerender } = renderWithI18n(
      <LazyDomainBoundary domain="lut" resetKey="lut-library">
        <LazyLut />
      </LazyDomainBoundary>,
    );
    expect(attempts).toBe(1);

    // Leave LUT BEFORE the first promise rejects.
    rerender(
      <I18nProvider>
        <div data-testid="away">Away</div>
      </I18nProvider>,
    );

    // Reject while unmounted.
    await act(async () => {
      rejectFirst(new Error("late 503"));
      await Promise.resolve();
    });

    // Return to LUT -> must automatically issue a fresh attempt and succeed.
    rerender(
      <I18nProvider>
        <LazyDomainBoundary domain="lut" resetKey="lut-library">
          <LazyLut />
        </LazyDomainBoundary>
      </I18nProvider>,
    );

    expect(await screen.findByTestId("lut-late-reject-ok")).toBeInTheDocument();
    expect(attempts).toBe(2);
  });

  it("auto-retries an always-mounted hidden domain when active flips back to true after a load error, without remounting healthy consumers", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    let attempts = 0;

    registerDomainLoaders({
      workshop: () => {
        attempts += 1;
        if (attempts === 1) {
          return Promise.reject(new Error("503 workshop"));
        }
        return Promise.resolve({
          WorkshopPanel: function DraftWorkshop() {
            const [draft, setDraft] = useState("initial");
            return (
              <input
                aria-label="workshop-draft"
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
              />
            );
          },
        } as never);
      },
    });

    const LazyWs = createDomainLazy("workshop", "ActiveToggleWs", (m) => m.WorkshopPanel);

    const { rerender } = renderWithI18n(
      <LazyDomainBoundary domain="workshop" active resetKey="workshop">
        <LazyWs />
      </LazyDomainBoundary>,
    );

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(attempts).toBe(1);

    // Hide Workshop (switch to converter), then return to Workshop -> auto-retries.
    rerender(
      <I18nProvider>
        <LazyDomainBoundary domain="workshop" active={false} resetKey="workshop">
          <LazyWs />
        </LazyDomainBoundary>
      </I18nProvider>,
    );
    rerender(
      <I18nProvider>
        <LazyDomainBoundary domain="workshop" active resetKey="workshop">
          <LazyWs />
        </LazyDomainBoundary>
      </I18nProvider>,
    );

    const input = await screen.findByLabelText("workshop-draft");
    expect(attempts).toBe(2);
    fireEvent.change(input, { target: { value: "unsaved-work" } });

    // Toggling active while healthy MUST preserve the draft without remounting.
    rerender(
      <I18nProvider>
        <LazyDomainBoundary domain="workshop" active={false} resetKey="workshop">
          <LazyWs />
        </LazyDomainBoundary>
      </I18nProvider>,
    );
    rerender(
      <I18nProvider>
        <LazyDomainBoundary domain="workshop" active resetKey="workshop">
          <LazyWs />
        </LazyDomainBoundary>
      </I18nProvider>,
    );
    expect(screen.getByLabelText("workshop-draft")).toHaveValue("unsaved-work");
    expect(attempts).toBe(2);
  });

  it("isolates synchronous render errors locally without resetting a healthy sibling consumer's form draft", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    let shouldCrash = true;

    registerDomainLoaders({
      converterAdvanced: () =>
        Promise.resolve({
          ReliefSettingsWidgetContent: function HealthyConsumer() {
            const [text, setText] = useState("my-draft");
            return (
              <input
                aria-label="healthy-draft"
                value={text}
                onChange={(e) => setText(e.target.value)}
              />
            );
          },
          OutlineSettingsWidgetContent: function CrashingConsumer() {
            if (shouldCrash) {
              throw new Error("local sync render crash");
            }
            return <div data-testid="local-recovered">Local OK</div>;
          },
        } as never),
    });

    const LazyHealthy = createDomainLazy("converterAdvanced", "HealthyDraft", (m) => m.ReliefSettingsWidgetContent);
    const LazyCrash = createDomainLazy("converterAdvanced", "CrashingSibling", (m) => m.OutlineSettingsWidgetContent);

    renderWithI18n(
      <>
        <LazyDomainBoundary domain="converterAdvanced" resetKey="healthy" variant="widget">
          <LazyHealthy />
        </LazyDomainBoundary>
        <LazyDomainBoundary domain="converterAdvanced" resetKey="crashing" variant="widget">
          <LazyCrash />
        </LazyDomainBoundary>
      </>,
    );

    const healthyInput = await screen.findByLabelText("healthy-draft");
    fireEvent.change(healthyInput, { target: { value: "edited-draft" } });
    expect(await screen.findByRole("alert")).toBeInTheDocument();

    shouldCrash = false;
    fireEvent.click(screen.getByRole("button", { name: translations.resources_retry.zh }));

    expect(await screen.findByTestId("local-recovered")).toBeInTheDocument();
    // Healthy sibling kept its exact instance and edited form draft!
    expect(screen.getByLabelText("healthy-draft")).toHaveValue("edited-draft");
  });

  it("keeps Escape and visible Cancel working in overlay pending state even with a custom fallback", () => {
    const onDismiss = vi.fn();
    const pending = new Promise<never>(() => {});
    function SuspendingAbout(): null {
      throw pending;
    }

    renderWithI18n(
      <LazyDomainBoundary
        domain="aboutDialog"
        variant="overlay"
        onDismiss={onDismiss}
        dismissLabel="关闭"
        fallback={<div data-testid="custom-spinner">Custom Spinner</div>}
      >
        <SuspendingAbout />
      </LazyDomainBoundary>,
    );

    expect(screen.getByTestId("custom-spinner")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "关闭" })).toBeInTheDocument();

    fireEvent.keyDown(window, { key: "Escape" });
    expect(onDismiss).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: "关闭" }));
    expect(onDismiss).toHaveBeenCalledTimes(2);
  });

  it("gives overlay error dialogs an accessible name and moves initial focus to Retry", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const trigger = document.createElement("button");
    document.body.appendChild(trigger);
    trigger.focus();

    registerDomainLoaders({
      settingsTools: () => Promise.reject(new Error("overlay failed")),
    });
    const LazyOverlay = createDomainLazy("settingsTools", "A11yOverlay", (m) => m.BugReportModal);

    renderWithI18n(
      <LazyDomainBoundary
        domain="settingsTools"
        resetKey="a11y-overlay"
        variant="overlay"
        errorLabel="加载失败提示"
        onDismiss={vi.fn()}
      >
        <LazyOverlay open onClose={vi.fn()} />
      </LazyDomainBoundary>,
    );

    const dialog = await screen.findByRole("dialog", { name: "加载失败提示" });
    expect(dialog).toBeInTheDocument();
    const retryBtn = screen.getByRole("button", { name: translations.resources_retry.zh });
    expect(retryBtn).toHaveFocus();
    trigger.remove();
  });
});
