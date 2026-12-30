import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import type { ComponentProps } from "react";
import type { TabId } from "../types/widget";
import App from "../App";
import { useWidgetStore } from "../stores/widgetStore";
import { workshopV3Runtime } from "../workshop/v3/loader";
const indicatorCompletions = vi.hoisted(() => [] as Array<(tab: TabId) => void>);

vi.mock("../components/widget/TabNavBar", async (original) => {
  const actual = await original<typeof import("../components/widget/TabNavBar")>();
  return {
    ...actual,
    default: (props: ComponentProps<typeof actual.default>) => {
      if (props.onIndicatorAnimationComplete) indicatorCompletions.push(props.onIndicatorAnimationComplete);
      // Control animation completion explicitly in jsdom, which has no layout.
      return <actual.default {...props} onIndicatorAnimationComplete={undefined} />;
    },
  };
});

// Mock apiClient to prevent real HTTP calls (health check)
vi.mock("../api/client", () => ({
  default: {
    get: vi.fn().mockResolvedValue({ data: { status: "ok" } }),
    post: vi.fn(),
  },
  apiErrorToVisibleMessage: vi.fn(
    (_error: unknown, fallback = "Request failed") => fallback,
  ),
}));

// Mock Scene3D to avoid Three.js rendering in jsdom
vi.mock("../components/Scene3D", () => ({
  default: ({ modelUrl, deferInitialization }: { modelUrl?: string; deferInitialization?: boolean }) => (
    <div data-testid="scene3d-mock" data-deferred={String(deferInitialization ?? false)}>{modelUrl ?? "no-model"}</div>
  ),
}));

// Mock calibration API to prevent CalibrationPanel network calls
vi.mock("../api/calibration", () => ({
  calibrationGenerate: vi.fn(),
  generateSingleStageKit: vi.fn(),
}));

// Mock converter API to prevent fetchLutList call during data init
vi.mock("../api/converter", () => ({
  fetchLutList: vi.fn().mockResolvedValue({ luts: [] }),
  convertPreview: vi.fn(),
  convertGenerate: vi.fn(),
  getFileUrl: vi.fn((id: string) => `/api/files/${id}`),
}));

beforeEach(() => {
  vi.clearAllMocks();
  indicatorCompletions.length = 0;
  // Reset widget store to default layout before each test
  useWidgetStore.getState().resetLayout();
  useWidgetStore.getState().setActiveTab("converter");
});

afterEach(async () => {
  await workshopV3Runtime.disposeAll();
});

describe("App Widget Toggles", () => {
  it("defers only converter re-entry until the indicator finishes and keeps the page shell visible", async () => {
    render(<App />);
    await screen.findByTestId("tab-converter");
    expect(await screen.findByTestId("scene3d-mock")).toHaveAttribute("data-deferred", "false");
    fireEvent.click(screen.getByTestId("tab-vectorizer"));
    expect(screen.queryByTestId("scene3d-mock")).toBeNull();
    fireEvent.click(screen.getByTestId("tab-converter"));
    expect(await screen.findByTestId("scene3d-mock")).toHaveAttribute("data-deferred", "true");
    expect(screen.getByTestId("studio-workspace")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("tab-converter"));
    expect(screen.getByTestId("scene3d-mock")).toHaveAttribute("data-deferred", "true");
    act(() => indicatorCompletions.at(-1)!("converter"));
    expect(screen.getByTestId("scene3d-mock")).toHaveAttribute("data-deferred", "false");
  });

  it("ignores completion from a converter entry interrupted by another tab", async () => {
    render(<App />);
    await screen.findByTestId("tab-converter");
    fireEvent.click(screen.getByTestId("tab-vectorizer"));
    fireEvent.click(screen.getByTestId("tab-converter"));
    const previousCompletion = indicatorCompletions.at(-1)!;
    fireEvent.click(screen.getByTestId("tab-vectorizer"));
    expect(screen.queryByTestId("scene3d-mock")).toBeNull();
    fireEvent.click(screen.getByTestId("tab-converter"));
    const currentCompletion = indicatorCompletions.at(-1)!;
    act(() => previousCompletion("converter"));
    expect(screen.getByTestId("scene3d-mock")).toHaveAttribute("data-deferred", "true");
    act(() => currentCompletion("converter"));
    expect(screen.getByTestId("scene3d-mock")).toHaveAttribute("data-deferred", "false");
  });

  it("clears a pending initialization when navigation is changed outside the header", async () => {
    render(<App />);
    await screen.findByTestId("tab-converter");
    fireEvent.click(screen.getByTestId("tab-vectorizer"));
    fireEvent.click(screen.getByTestId("tab-converter"));
    act(() => useWidgetStore.getState().setActiveTab("vectorizer"));
    expect(screen.queryByTestId("scene3d-mock")).toBeNull();
    act(() => useWidgetStore.getState().setActiveTab("converter"));
    expect(screen.getByTestId("scene3d-mock")).toHaveAttribute("data-deferred", "false");
  });

  function openWidgetMenu() {
    fireEvent.click(screen.getByTestId("panel-controls-toggle"));
  }

  it("renders the Studio inspector and project toolbar instead of the legacy converter widget menu", async () => {
    render(<App />);
    await screen.findByTestId("tab-converter");
    expect(screen.getByTestId("studio-workspace")).toBeInTheDocument();
    expect(screen.getByTestId("project-toolbar-import-btn")).toBeVisible();
    expect(screen.getByTestId("inspector-scope-switch")).toBeVisible();
    expect(screen.getByTestId("inspector-tab-preview")).toBeVisible();
    expect(screen.queryByTestId("panel-controls-toggle")).not.toBeInTheDocument();
    expect(screen.queryByTestId("widget-toggle-basic-settings")).not.toBeInTheDocument();
  });

  it("shows the model texture panel toggle only under the Creative Center sub-tab", async () => {
    render(<App />);
    await screen.findByTestId("tab-converter");

    // Core sub-tab (核心设置) must not offer the model texture panel.
    // 核心设置子页签不得提供模型贴图面板。
    openWidgetMenu();
    expect(
      screen.queryByTestId("widget-toggle-model-surface-settings"),
    ).not.toBeInTheDocument();

    // Switch to the Creative Center (创意中心) sub-tab and reopen the menu.
    fireEvent.click(screen.getByTestId("subtab-converter-advanced"));
    openWidgetMenu();

    const modelSurfaceToggle = screen.getByTestId("widget-toggle-model-surface-settings");
    expect(modelSurfaceToggle).toBeInTheDocument();
    expect(modelSurfaceToggle.className).toContain("bg-blue-50");
  });

  it("does not show widget toggles on LUT pages rendered as full panels", async () => {
    render(<App />);
    await screen.findByTestId("tab-converter");

    fireEvent.click(screen.getByTestId("tab-lut-management"));
    openWidgetMenu();

    expect(screen.queryByTestId("widget-toggle-calibration")).not.toBeInTheDocument();
    expect(screen.queryByTestId("widget-toggle-extractor")).not.toBeInTheDocument();
    expect(screen.queryByTestId("widget-toggle-lut-manager")).not.toBeInTheDocument();
    expect(screen.queryByTestId("widget-toggle-five-color")).not.toBeInTheDocument();
    expect(screen.queryByTestId("widget-reset-layout")).not.toBeInTheDocument();
  });

  it("opens Creative Workshop without exposing converter widget controls", async () => {
    render(<App />);
    await screen.findByTestId("tab-converter");
    await waitFor(() => {
      expect(screen.getByTestId("header-menu-button")).toHaveAttribute(
        "data-backend-status",
        "ok",
      );
    });

    fireEvent.click(screen.getByTestId("tab-workshop"));

    await screen.findByRole("heading", { name: "创意工坊" }, { timeout: 5_000 });
    expect(
      screen.getByTestId("panel-controls-toggle").parentElement,
    ).toHaveClass("invisible");
    expect(
      screen.queryByTestId("widget-toggle-basic-settings"),
    ).not.toBeInTheDocument();
  });

  it("defaults to the core inspector with all five tabs and layout canvas", async () => {
    render(<App />);
    await screen.findByTestId("tab-converter");
    const core = screen.getByTestId("inspector-tab-object");
    expect(core).toHaveAttribute("aria-selected", "true");
    for (const id of ["advanced", "color", "stack", "preview"]) {
      expect(screen.getByTestId(`inspector-tab-${id}`)).toHaveAttribute("aria-selected", "false");
    }
    expect(screen.getByTestId("studio-layout-stage")).toBeInTheDocument();
  });

  it("switches inspector panels when a tab is clicked", async () => {
    render(<App />);
    await screen.findByTestId("tab-converter");
    const core = screen.getByTestId("inspector-tab-object");
    const advanced = screen.getByTestId("inspector-tab-advanced");
    fireEvent.click(advanced);
    expect(core).toHaveAttribute("aria-selected", "false");
    expect(advanced).toHaveAttribute("aria-selected", "true");
    expect(document.getElementById(advanced.getAttribute("aria-controls")!)).toBeVisible();
    expect(document.getElementById(core.getAttribute("aria-controls")!)).not.toBeVisible();
  });

  it("returns to the core inspector on a second tab selection", async () => {
    render(<App />);
    await screen.findByTestId("tab-converter");
    const core = screen.getByTestId("inspector-tab-object");
    const advanced = screen.getByTestId("inspector-tab-advanced");
    fireEvent.click(advanced);
    fireEvent.click(core);
    expect(advanced).toHaveAttribute("aria-selected", "false");
    expect(core).toHaveAttribute("aria-selected", "true");
    expect(document.getElementById(core.getAttribute("aria-controls")!)).toBeVisible();
  });

  it("exposes project undo and redo controls rather than the legacy widget-layout reset", async () => {
    render(<App />);
    await screen.findByTestId("tab-converter");
    expect(screen.getByTestId("project-toolbar-import-btn")).toBeVisible();
    const toolbar = screen.getByTestId("project-toolbar-import-btn").closest(".studio-toolbar-actions") as HTMLElement;
    expect(within(toolbar).getByRole("button", { name: "撤销" })).toBeDisabled();
    expect(within(toolbar).getByRole("button", { name: "重做" })).toBeDisabled();
    expect(screen.queryByTestId("widget-reset-layout")).not.toBeInTheDocument();
  });

  it("opens a workspace plugin as a workshop sub-tab and falls back to workshop when disposed", async () => {
    const unmount = vi.fn();
    await act(() => workshopV3Runtime.activate({
      manifestVersion: 3,
      id: "lab.frame",
      version: "0.0.1",
      entry: "index.js",
      nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
      requiredCapabilities: ["ui"],
      source: "local",
    }, {
      moduleLoader: async () => ({
        activate(host) {
          host.ui.register({
            id: "frame",
            slot: "workspace.tab",
            title: "装裱画框",
            titleByLocale: { zh: "装裱画框", en: "Picture Frame" },
          });
        },
        mount(_slot, container) {
          container.textContent = "frame-plugin-view";
          return unmount;
        },
      }),
    }));

    render(<App />);
    await screen.findByTestId("tab-converter");
    expect(screen.getAllByTestId(/^tab-(converter|material-management|lut-management|vectorizer|workshop|settings)$/)).toHaveLength(6);
    expect(screen.queryByTestId("tab-workshop-plugin-lab.frame/frame")).toBeNull();
    expect(screen.queryByTestId("subtab-workshop-plugin-lab.frame/frame")).toBeNull();
    expect(screen.queryByText("frame-plugin-view")).toBeNull();

    fireEvent.click(screen.getByTestId("tab-workshop"));
    expect(await screen.findByTestId("subtab-workshop-manager")).toBeInTheDocument();
    expect(screen.getByTestId("subtab-workshop-plugin-lab.frame/frame")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("subtab-workshop-plugin-lab.frame/frame"));
    expect(await screen.findByText("frame-plugin-view")).toBeVisible();
    expect(screen.queryByTestId("scene3d-mock")).toBeNull();
    expect(screen.getByTestId("tab-workshop").className).toContain("nav-tab-selected-text");

    fireEvent.click(screen.getByTestId("tab-converter"));
    expect(screen.getByText("frame-plugin-view")).toBeInTheDocument();
    expect(unmount).not.toHaveBeenCalled();
    expect(screen.queryByTestId("subtab-workshop-manager")).toBeNull();

    fireEvent.click(screen.getByTestId("tab-workshop"));
    fireEvent.click(screen.getByTestId("subtab-workshop-plugin-lab.frame/frame"));
    expect(await screen.findByText("frame-plugin-view")).toBeVisible();

    await act(() => workshopV3Runtime.dispose("lab.frame"));
    await waitFor(() => expect(useWidgetStore.getState().activeTab).toBe("workshop"));
    expect(screen.queryByTestId("subtab-workshop-plugin-lab.frame/frame")).toBeNull();
    expect(screen.queryByTestId("subtab-workshop-manager")).toBeNull();
    expect(screen.queryByText("frame-plugin-view")).toBeNull();
    expect(screen.getAllByTestId(/^tab-(converter|material-management|lut-management|vectorizer|workshop|settings)$/)).toHaveLength(6);
  });
});
