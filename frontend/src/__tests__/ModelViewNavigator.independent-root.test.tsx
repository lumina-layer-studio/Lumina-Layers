import { act, render } from "@testing-library/react";
import { createRoot } from "react-dom/client";
import type { ReactNode } from "react";
import { PerspectiveCamera } from "three";
import { describe, expect, it, vi } from "vitest";
import { I18nProvider } from "../i18n/context";
import { useSettingsStore } from "../stores/settingsStore";
import { ModelViewNavigator } from "../components/modelSurface/ModelViewNavigator";

vi.unmock("../i18n/context");

const overlay = vi.hoisted(() => ({ children: null as ReactNode }));
vi.mock("../components/modelSurface/overlayLayout", () => ({
  CanvasOverlayHtml: ({ children }: { children: ReactNode }) => {
    overlay.children = children;
    return null;
  },
}));
vi.mock("@react-three/fiber", () => ({
  useFrame: () => undefined,
  useThree: (select: (state: { camera: PerspectiveCamera }) => unknown) =>
    select({ camera: new PerspectiveCamera() }),
}));
vi.mock("../components/ui/WikiTooltip", () => ({
  default: ({ children }: { children: ReactNode }) => children,
}));

describe("view navigator across the Html root boundary", () => {
  it.each(["zh", "en"] as const)("resolves axis labels before the detached %s root", (language) => {
    const previous = useSettingsStore.getState().language;
    useSettingsStore.setState({ language });
    const parent = render(<I18nProvider><ModelViewNavigator
      display={{ featureEdges: true, navigator: true, axes: true, labels: true, zoomButton: false, gridLines: false }}
      commandedView={null} onView={vi.fn()}
    /></I18nProvider>);
    const host = document.createElement("div");
    document.body.append(host);
    const root = createRoot(host);
    try {
      // This is a distinct React root, not a portal or a context-preserving mock.
      act(() => root.render(overlay.children));
      expect([...host.querySelectorAll("[data-view-cube-axis-label]")].map(el => el.textContent))
        .toEqual(["X", "Y", "Z"]);
      expect(host.textContent).not.toMatch(/common_axis_[xyz]/);
    } finally {
      act(() => root.unmount());
      host.remove();
      parent.unmount();
      useSettingsStore.setState({ language: previous });
    }
  });
});
