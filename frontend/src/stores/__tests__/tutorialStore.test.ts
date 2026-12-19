import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../analytics/umami", () => ({ trackLuminaEvent: vi.fn() }));

import { trackLuminaEvent } from "../../analytics/umami";
import { TUTORIAL_STEPS } from "../../data/tutorialSteps";
import type { WidgetId, WidgetLayoutState } from "../../types/widget";
import {
  readTutorialProgress,
  TUTORIAL_STORAGE_KEY,
  TUTORIAL_WORKSPACE_STORAGE_KEY,
  writeTutorialProgress,
} from "../../utils/tutorialProgress";
import { useTutorialStore } from "../tutorialStore";
import { DEFAULT_LAYOUT, useWidgetStore } from "../widgetStore";

const trackMock = vi.mocked(trackLuminaEvent);
const TOTAL = TUTORIAL_STEPS.length;

function freshLayout(): Record<WidgetId, WidgetLayoutState> {
  return Object.fromEntries(
    Object.entries(DEFAULT_LAYOUT).map(([id, layout]) => [id, { ...layout }]),
  ) as Record<WidgetId, WidgetLayoutState>;
}

function eventsNamed(name: string) {
  return trackMock.mock.calls.filter(([eventName]) => eventName === name);
}

describe("tutorialStore", () => {
  beforeEach(() => {
    localStorage.clear();
    trackMock.mockClear();
    useTutorialStore.setState({
      phase: "idle",
      stepIndex: 0,
      trigger: "auto",
      startedAtMs: null,
      autoOfferAbortedOnLoadError: false,
    });
    useWidgetStore.setState({
      widgets: freshLayout(),
      activeTab: "converter",
      activeConverterSubTab: "core",
      color2DOverlayOpen: false,
    });
  });

  it("keeps auto-offering first-run onboarding until completed", () => {
    useTutorialStore.getState().offerFirstRun();

    expect(useTutorialStore.getState().phase).toBe("welcome");
    expect(useTutorialStore.getState().trigger).toBe("auto");
    expect(readTutorialProgress()).toBeNull();
    expect(eventsNamed("lumina_tutorial_offered")).toHaveLength(1);

    // Simulating a reload before completion still auto-offers mandatory onboarding.
    useTutorialStore.setState({ phase: "idle" });
    useTutorialStore.getState().offerFirstRun();

    expect(useTutorialStore.getState().phase).toBe("welcome");
    expect(eventsNamed("lumina_tutorial_offered")).toHaveLength(2);
  });

  it("does not auto-offer once onboarding has been completed", () => {
    writeTutorialProgress("completed");

    useTutorialStore.getState().offerFirstRun();

    expect(useTutorialStore.getState().phase).toBe("idle");
    expect(trackMock).not.toHaveBeenCalled();
  });

  it("still auto-offers when only a legacy offered or skipped record exists", () => {
    writeTutorialProgress("offered");
    useTutorialStore.getState().offerFirstRun();
    expect(useTutorialStore.getState().phase).toBe("welcome");

    useTutorialStore.setState({ phase: "idle" });
    writeTutorialProgress("skipped");
    useTutorialStore.getState().offerFirstRun();
    expect(useTutorialStore.getState().phase).toBe("welcome");
  });

  it("treats an unreadable record as not offered", () => {
    localStorage.setItem(TUTORIAL_STORAGE_KEY, "{not json");

    useTutorialStore.getState().offerFirstRun();

    expect(useTutorialStore.getState().phase).toBe("welcome");
  });

  it("starts the tour from the welcome and reports the first step", () => {
    const store = useTutorialStore.getState();
    store.offerFirstRun();
    store.startTour("auto");

    const state = useTutorialStore.getState();
    expect(state.phase).toBe("touring");
    expect(state.stepIndex).toBe(0);
    expect(trackMock).toHaveBeenCalledWith("lumina_tutorial_started", { trigger: "auto" });
    expect(trackMock).toHaveBeenCalledWith("lumina_tutorial_step_view", {
      trigger: "auto",
      step_id: "device-settings",
      step_index: 1,
      total_steps: TOTAL,
    });
  });

  it("walks every step and records completion", () => {
    const store = useTutorialStore.getState();
    store.startTour("manual");
    for (let i = 0; i < TOTAL; i += 1) {
      useTutorialStore.getState().next();
    }

    expect(useTutorialStore.getState().phase).toBe("idle");
    expect(readTutorialProgress()?.outcome).toBe("completed");
    expect(eventsNamed("lumina_tutorial_step_view")).toHaveLength(TOTAL);
    const [completed] = eventsNamed("lumina_tutorial_completed");
    expect(completed?.[1]).toMatchObject({ trigger: "manual", total_steps: TOTAL });
    expect(eventsNamed("lumina_tutorial_skipped")).toHaveLength(0);
  });

  it("back is a no-op on the first step and returns one step otherwise", () => {
    const store = useTutorialStore.getState();
    store.startTour("auto");
    useTutorialStore.getState().back();
    expect(useTutorialStore.getState().stepIndex).toBe(0);

    useTutorialStore.getState().next();
    useTutorialStore.getState().next();
    useTutorialStore.getState().back();
    expect(useTutorialStore.getState().stepIndex).toBe(1);
  });

  it("blocks normal skips during mandatory first-run onboarding", () => {
    const store = useTutorialStore.getState();
    store.offerFirstRun();
    store.skip("welcome");
    expect(useTutorialStore.getState().phase).toBe("welcome");
    expect(readTutorialProgress()).toBeNull();

    store.startTour("auto");
    useTutorialStore.getState().next();
    useTutorialStore.getState().skip("skip_button");
    useTutorialStore.getState().skip("escape");

    expect(useTutorialStore.getState().phase).toBe("touring");
    expect(readTutorialProgress()).toBeNull();
    expect(eventsNamed("lumina_tutorial_skipped")).toHaveLength(0);
  });

  it("completes and closes mandatory onboarding when skipped via escape_sequence", () => {
    const store = useTutorialStore.getState();
    store.startTour("auto");
    useTutorialStore.getState().next();
    useTutorialStore.getState().next();

    useTutorialStore.getState().skip("escape_sequence");

    expect(useTutorialStore.getState().phase).toBe("idle");
    expect(readTutorialProgress()?.outcome).toBe("completed");
    const [skipped] = eventsNamed("lumina_tutorial_skipped");
    expect(skipped?.[1]).toMatchObject({
      trigger: "auto",
      via: "escape_sequence",
      step_id: "materials-open",
      step_index: 3,
      total_steps: TOTAL,
    });
  });

  it("persists completed state when escape_sequence exits the mandatory welcome dialog", () => {
    const store = useTutorialStore.getState();
    store.offerFirstRun();
    store.skip("escape_sequence");

    expect(useTutorialStore.getState().phase).toBe("idle");
    expect(readTutorialProgress()?.outcome).toBe("completed");
    const [skipped] = eventsNamed("lumina_tutorial_skipped");
    expect(skipped?.[1]).toMatchObject({
      trigger: "auto",
      via: "escape_sequence",
      step_id: "welcome",
      step_index: 0,
    });
  });

  it("preserves completed status when manually reopened tutorial is skipped", () => {
    writeTutorialProgress("completed");
    useTutorialStore.getState().startTour("manual");
    useTutorialStore.getState().next();

    useTutorialStore.getState().skip("skip_button");

    expect(useTutorialStore.getState().phase).toBe("idle");
    expect(readTutorialProgress()?.outcome).toBe("completed");
  });

  it("opens the page and panel a step needs", () => {
    useWidgetStore.setState((state) => ({
      activeTab: "settings",
      activeConverterSubTab: "color",
      color2DOverlayOpen: true,
      widgets: {
        ...state.widgets,
        "basic-settings": { ...state.widgets["basic-settings"], visible: false, collapsed: true },
        "action-bar": { ...state.widgets["action-bar"], collapsed: true },
      },
    }));

    useTutorialStore.getState().startTour("manual");
    useTutorialStore.getState().next(); // image-upload

    let widgets = useWidgetStore.getState();
    expect(widgets.activeTab).toBe("converter");
    expect(widgets.activeConverterSubTab).toBe("core");
    expect(widgets.color2DOverlayOpen).toBe(false);
    expect(widgets.widgets["basic-settings"]).toMatchObject({ visible: true, collapsed: false });

    const previewIndex = TUTORIAL_STEPS.findIndex((step) => step.id === "preview");
    useTutorialStore.setState({ stepIndex: previewIndex - 1 });
    useTutorialStore.getState().next();

    widgets = useWidgetStore.getState();
    expect(widgets.widgets["action-bar"]).toMatchObject({ visible: true, collapsed: false });
  });

  function hideAndCollapseWorkspace() {
    useWidgetStore.setState((state) => ({
      activeTab: "settings",
      activeConverterSubTab: "color",
      color2DOverlayOpen: true,
      widgets: {
        ...state.widgets,
        "basic-settings": { ...state.widgets["basic-settings"], visible: false, collapsed: true },
        "action-bar": { ...state.widgets["action-bar"], collapsed: true },
      },
    }));
  }

  function expectOriginalWorkspace() {
    const widgets = useWidgetStore.getState();
    expect(widgets.activeTab).toBe("settings");
    expect(widgets.activeConverterSubTab).toBe("color");
    expect(widgets.color2DOverlayOpen).toBe(true);
    expect(widgets.widgets["basic-settings"]).toMatchObject({ visible: false, collapsed: true });
    expect(widgets.widgets["action-bar"]).toMatchObject({ collapsed: true });
  }

  it("restores the user's page and panels when the tour is skipped", () => {
    hideAndCollapseWorkspace();

    useTutorialStore.getState().startTour("manual");
    useTutorialStore.getState().next(); // opens basic-settings
    expect(useWidgetStore.getState().activeTab).toBe("converter");

    useTutorialStore.getState().skip("escape");

    expectOriginalWorkspace();
  });

  it("restores the user's page and panels when the tour finishes", () => {
    hideAndCollapseWorkspace();

    useTutorialStore.getState().startTour("manual");
    for (let i = 0; i < TOTAL; i += 1) {
      useTutorialStore.getState().next();
    }

    expect(useTutorialStore.getState().phase).toBe("idle");
    expectOriginalWorkspace();
  });

  it("moves on when the user opens the material picker themselves", () => {
    const openIndex = TUTORIAL_STEPS.findIndex((step) => step.id === "materials-open");
    useTutorialStore.getState().startTour("manual");
    useTutorialStore.setState({ stepIndex: openIndex });

    useTutorialStore.getState().notifyMaterialPicker(false);
    expect(useTutorialStore.getState().stepIndex).toBe(openIndex);
    useTutorialStore.getState().notifyMaterialPicker(true);
    expect(TUTORIAL_STEPS[useTutorialStore.getState().stepIndex].id).toBe("picker-palette");
  });

  it("jumps to the summary when the user closes the picker during its steps", () => {
    const cardsIndex = TUTORIAL_STEPS.findIndex((step) => step.id === "picker-cards");
    useTutorialStore.getState().startTour("manual");
    useTutorialStore.setState({ stepIndex: cardsIndex });

    useTutorialStore.getState().notifyMaterialPicker(false);
    expect(TUTORIAL_STEPS[useTutorialStore.getState().stepIndex].id).toBe("materials-summary");
  });

  it("ignores picker changes outside the tour and on unrelated steps", () => {
    useTutorialStore.getState().notifyMaterialPicker(true);
    expect(useTutorialStore.getState().phase).toBe("idle");

    useTutorialStore.getState().startTour("manual");
    useTutorialStore.getState().notifyMaterialPicker(true);
    expect(useTutorialStore.getState().stepIndex).toBe(0);
  });

  it("keeps panels the tour did not change as the user left them", () => {
    useTutorialStore.getState().startTour("manual");
    useTutorialStore.getState().next();
    // The user collapses an already-open panel during an interactive step.
    useWidgetStore.getState().toggleCollapse("action-bar");

    useTutorialStore.getState().skip("skip_button");

    expect(useWidgetStore.getState().widgets["action-bar"].collapsed).toBe(true);
  });

  it("restores the user's workspace after a reload interrupts the tour", async () => {
    hideAndCollapseWorkspace();
    useTutorialStore.getState().startTour("manual");
    useTutorialStore.getState().next(); // switches page and opens basic-settings
    expect(useWidgetStore.getState().activeTab).toBe("converter");

    // Reload: in-memory stores are rebuilt from browser storage only.
    vi.resetModules();
    const reloadedWidgets = (await import("../widgetStore")).useWidgetStore;
    const reloadedTutorial = (await import("../tutorialStore")).useTutorialStore;
    expect(reloadedWidgets.getState().activeTab).toBe("converter");

    reloadedTutorial.getState().recoverInterruptedTour();

    const widgets = reloadedWidgets.getState();
    expect(widgets.activeTab).toBe("settings");
    expect(widgets.activeConverterSubTab).toBe("color");
    expect(widgets.widgets["basic-settings"]).toMatchObject({ visible: false, collapsed: true });
    expect(localStorage.getItem(TUTORIAL_WORKSPACE_STORAGE_KEY)).toBeNull();
  });

  it("clears the stored workspace snapshot on a normal exit", () => {
    useTutorialStore.getState().startTour("manual");
    expect(localStorage.getItem(TUTORIAL_WORKSPACE_STORAGE_KEY)).not.toBeNull();

    useTutorialStore.getState().skip("skip_button");

    expect(localStorage.getItem(TUTORIAL_WORKSPACE_STORAGE_KEY)).toBeNull();
  });

  it("blocks manual startTour from overwriting an active mandatory first-run welcome", () => {
    useTutorialStore.getState().offerFirstRun();
    expect(useTutorialStore.getState()).toMatchObject({
      phase: "welcome",
      trigger: "auto",
    });

    // Attempting to enter manual tour must NOT downgrade trigger to "manual"
    // or allow a single-Escape bypass.
    useTutorialStore.getState().startTour("manual");
    expect(useTutorialStore.getState()).toMatchObject({
      phase: "welcome",
      trigger: "auto",
    });

    useTutorialStore.getState().skip("escape");
    expect(useTutorialStore.getState().phase).toBe("welcome");

    // Starting the tour via the auto welcome CTA still transitions normally.
    useTutorialStore.getState().startTour("auto");
    expect(useTutorialStore.getState()).toMatchObject({
      phase: "touring",
      trigger: "auto",
    });
  });

  it("suppresses repeated auto-offer in the current session after abortOnLoadError without persisting completion, and resets on manual start, retry, or reload", async () => {
    useTutorialStore.getState().offerFirstRun();
    expect(useTutorialStore.getState().phase).toBe("welcome");

    useTutorialStore.getState().abortOnLoadError();
    expect(useTutorialStore.getState()).toMatchObject({
      phase: "idle",
      autoOfferAbortedOnLoadError: true,
    });
    expect(readTutorialProgress()).toBeNull();

    // Re-calling offerFirstRun in the same session short-circuits instead of looping.
    useTutorialStore.getState().offerFirstRun();
    expect(useTutorialStore.getState().phase).toBe("idle");
    expect(eventsNamed("lumina_tutorial_offered")).toHaveLength(1);

    // Explicit retry clears the session guard.
    useTutorialStore.getState().clearAutoOfferAbortedOnLoadError();
    expect(useTutorialStore.getState().autoOfferAbortedOnLoadError).toBe(false);

    // Abort again, then explicitly launching manual tour clears the guard and runs normally.
    useTutorialStore.getState().offerFirstRun();
    useTutorialStore.getState().abortOnLoadError();
    expect(useTutorialStore.getState().autoOfferAbortedOnLoadError).toBe(true);

    useTutorialStore.getState().startTour("manual");
    expect(useTutorialStore.getState()).toMatchObject({
      phase: "touring",
      trigger: "manual",
      autoOfferAbortedOnLoadError: false,
    });
    expect(readTutorialProgress()).toBeNull();

    // Next session (fresh module reload) still qualifies for first-run auto-offer.
    vi.resetModules();
    const reloadedTutorial = (await import("../tutorialStore")).useTutorialStore;
    expect(reloadedTutorial.getState().autoOfferAbortedOnLoadError).toBe(false);
    reloadedTutorial.getState().offerFirstRun();
    expect(reloadedTutorial.getState()).toMatchObject({
      phase: "welcome",
      trigger: "auto",
    });
  });
});

