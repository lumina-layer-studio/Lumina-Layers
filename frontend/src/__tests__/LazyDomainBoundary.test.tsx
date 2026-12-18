import { describe, it, expect, vi, afterEach } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { I18nProvider } from "../i18n/context";
import { LazyDomainBoundary } from "../components/LazyDomainBoundary";
import { translations } from "../i18n/translations";

function renderWithI18n(ui: React.ReactElement) {
  return render(<I18nProvider>{ui}</I18nProvider>);
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("LazyDomainBoundary", () => {
  it("catches chunk load errors, retries on click, and resets when resetKey changes", () => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    let shouldFail = true;

    function FlakyPanel() {
      if (shouldFail) {
        throw new Error("chunk load failed");
      }
      return <div data-testid="loaded-panel">ok</div>;
    }

    const { rerender } = renderWithI18n(
      <LazyDomainBoundary resetKey="tab-a">
        <FlakyPanel />
      </LazyDomainBoundary>,
    );

    expect(screen.getByRole("alert")).toHaveTextContent(
      translations.resource_feedback_load_failed.zh,
    );
    expect(consoleError).toHaveBeenCalled();

    shouldFail = false;
    fireEvent.click(screen.getByRole("button", { name: translations.resources_retry.zh }));
    expect(screen.getByTestId("loaded-panel")).toBeInTheDocument();

    shouldFail = true;
    rerender(
      <I18nProvider>
        <LazyDomainBoundary resetKey="tab-a">
          <FlakyPanel />
        </LazyDomainBoundary>
      </I18nProvider>,
    );
    expect(screen.getByRole("alert")).toBeInTheDocument();

    shouldFail = false;
    rerender(
      <I18nProvider>
        <LazyDomainBoundary resetKey="tab-b">
          <FlakyPanel />
        </LazyDomainBoundary>
      </I18nProvider>,
    );
    expect(screen.getByTestId("loaded-panel")).toBeInTheDocument();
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
});
