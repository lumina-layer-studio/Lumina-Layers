import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import LuminaBoxGuidedCapture from "../components/LuminaBoxGuidedCapture";
import { useLuminaBoxGuided } from "../hooks/useLuminaBoxGuided";
import { buildBoxGuideSteps } from "../api/luminaBoxGuidePlan";
import { gradientDataset } from "./fixtures/backedGradient";
import { translations } from "../i18n/translations";
import type { LuminaBoxMaterialDataset } from "../api/luminaBoxMaterials";

vi.mock("../hooks/useLuminaBoxGuided", () => ({ useLuminaBoxGuided: vi.fn() }));
const connection = vi.hoisted(() => ({
  fresh: true,
  frame: { cal: 7, live_supported: true } as { cal: number; live_supported: boolean } | null,
}));
const i18n = vi.hoisted(() => ({ lang: "zh" as "zh" | "en" }));
const setupMock = vi.hoisted(() => ({
  rememberBackings: vi.fn(),
  refresh: vi.fn(),
  nextMaterial: vi.fn(),
  update: vi.fn(),
  setMode: vi.fn(),
  create: vi.fn(),
}));
vi.mock("../hooks/useLuminaBoxDeviceConnection", () => ({
  useLuminaBoxDeviceConnection: () => ({
    state: connection.fresh ? "connected" : "waiting",
    enabled: true,
    choose: vi.fn(),
    pause: vi.fn(),
    resume: vi.fn(),
  }),
}));
vi.mock("../hooks/useLuminaBoxMaterialSetup", () => ({
  useLuminaBoxMaterialSetup: () => ({
    draft: { name: "", brand: "", material_type: "PLA", whiteId: "", blackId: "", whiteName: "", blackName: "" },
    update: setupMock.update,
    backings: [],
    mode: "material" as const,
    setMode: setupMock.setMode,
    loading: false,
    creating: false,
    error: "",
    canCreate: false,
    validBackings: false,
    refresh: setupMock.refresh,
    rememberBackings: setupMock.rememberBackings,
    create: setupMock.create,
    nextMaterial: setupMock.nextMaterial,
  }),
}));
vi.mock("../hooks/useLuminaBoxPanelController", () => ({
  useLuminaBoxPanelController: () => ({
    fresh: connection.fresh,
    hasFrame: !!connection.frame, cal: connection.frame?.cal ?? 0, liveSupported: !!connection.frame?.live_supported,
    controlsReady: true,
    notice: "",
    press: vi.fn(),
  }),
}));
vi.mock("../components/LuminaBoxGuideScene", () => ({ default: () => null }));
vi.mock("../i18n/context", () => ({
  useI18n: () => ({
    lang: i18n.lang,
    t: (key: string) => (translations as Record<string, { zh: string; en: string }>)[key]?.[i18n.lang] ?? key,
  }),
}));
afterEach(() => {
  cleanup();
  i18n.lang = "zh";
  connection.fresh = true;
  connection.frame = { cal: 7, live_supported: true };
  vi.clearAllMocks();
});

function guideState(done = false) {
  const dataset: LuminaBoxMaterialDataset = {
    ...gradientDataset(),
    dataset_id: "test-white",
    name: "白料测试",
    workflow: { kind: "material", material_symbol: "material", reference_id: "reference" },
    selected_capture_ids: {},
  };
  const steps = buildBoxGuideSteps([dataset], true);
  for (const step of steps.slice(0, done ? 14 : 7)) {
    dataset.selected_capture_ids[`material:${step.target.backing}:${step.thickness.toFixed(2)}`] =
      `capture-${step.target.backing}-${step.patchIndex}`;
  }
  return {
    datasets: [dataset],
    dataset,
    completedIds: [dataset.dataset_id],
    outcome: "readings",
    nextSteps: steps.slice(done ? 14 : 7),
    session: done ? null : { captureId: "run", steps, index: 7 },
    step: steps[done ? 13 : 7],
    phase: done ? "done" : "placing",
    busy: !done,
    serial: { status: "connected" },
    live: null,
    liveSample: null,
    usbBusy: false,
    captureMode: "auto",
    sampleCount: 0,
    generate: false,
    error: null,
    manualRequested: false,
    acceptingConfirmation: true,
    loading: false,
    pause: vi.fn(),
    resume: vi.fn(),
    reset: vi.fn(),
    confirmPosition: vi.fn(),
    resumeLive: vi.fn(),
    setMonitorEnabled: vi.fn(),
    setCaptureMode: vi.fn(),
    setGenerate: vi.fn(),
    startDataset: vi.fn(),
    deleteDataset: vi.fn(),
  } as unknown as ReturnType<typeof useLuminaBoxGuided>;
}

describe("completed strip and next-strip progress", () => {
  it.each([
    ["zh", "裸白背板读数异常", /同一面.*贴热床/, /匀光板/, /原位复测.*98%/],
    ["en", "Bare white backing reading out of range", /same face.*print bed/, /diffuser/, /without moving.*98%/],
  ] as const)("shows the calibration checks and XYZ values in %s", (lang, title, face, diffuser, retest) => {
    i18n.lang = lang;
    vi.mocked(useLuminaBoxGuided).mockReturnValue({ ...guideState(), phase: "error", busy: false,
      reflectanceWarning: { code: "box_bare_white_out_of_range", reflectance_percent_xyz: [122.9, 122.8, 132.4] },
    } as ReturnType<typeof useLuminaBoxGuided>);
    render(<LuminaBoxGuidedCapture />);
    const alert = screen.getByRole("alert");
    expect(within(alert).getByText(title)).toBeVisible();
    expect(within(alert).getByText(/X.*122.90%.*Y.*122.80%.*Z.*132.40%/)).toBeVisible();
    expect(within(alert).getByText(face)).toBeVisible();
    expect(within(alert).getByText(diffuser)).toBeVisible();
    expect(within(alert).getByText(retest)).toBeVisible();
  });

  it.each(["zh", "en"] as const)("offers archive-only recovery after fitting in %s", async lang => {
    i18n.lang = lang;
    const guide = guideState();
    const confirmReflectance = vi.fn();
    vi.mocked(useLuminaBoxGuided).mockReturnValue({ ...guide, phase: "error", busy: false,
      session: { ...guide.session!, index: guide.session!.steps.length },
      reflectanceWarning: { code: "box_bare_white_above_reference", reflectance_percent_xyz: [122.9, 122.78, 132.41] },
      canConfirmReflectance: true, reflectanceStage: "archive", confirmReflectance,
    });
    render(<LuminaBoxGuidedCapture />);
    expect(screen.queryByText(translations.box_guide_finished_pending[lang])).not.toBeInTheDocument();
    expect(await screen.findByText(translations.box_guide_archive_pending[lang])).toBeVisible();
    expect(screen.getByRole("button", { name: translations.box_guide_retry_archive[lang] })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: translations.box_bare_white_confirm_archive[lang] }));
    expect(confirmReflectance).toHaveBeenCalledOnce();
    expect(guide.resume).not.toHaveBeenCalled();
  });

  it("shows the lamp warmup, disables confirmation, and enables it for the next manual step", () => {
    const guide = guideState();
    vi.mocked(useLuminaBoxGuided).mockReturnValue({ ...guide, phase: "warming", captureMode: "manual" });
    const view = render(<LuminaBoxGuidedCapture />);
    expect(screen.getByText(translations.box_guide_phase_warming.zh)).toBeVisible();
    const confirm = screen.getByRole("button", { name: translations.box_live_capture_here.zh });
    expect(confirm).toBeDisabled();
    fireEvent.click(confirm);
    expect(guide.confirmPosition).not.toHaveBeenCalled();
    vi.mocked(useLuminaBoxGuided).mockReturnValue({ ...guide, phase: "manual", captureMode: "manual" });
    view.rerender(<LuminaBoxGuidedCapture />);
    fireEvent.click(confirm);
    expect(guide.confirmPosition).toHaveBeenCalledOnce();
  });

  it("exposes capture mode and auto-generate preferences while paused", () => {
    const guide = guideState();
    connection.frame = null;
    vi.mocked(useLuminaBoxGuided).mockReturnValue({ ...guide, phase: "paused", busy: false, captureMode: "manual", generate: false });
    render(<LuminaBoxGuidedCapture />);
    const modes = screen.getByRole("group", { name: translations.box_live_capture_mode.zh });
    expect(within(modes).getAllByRole("button").map(b => [b.hasAttribute("disabled"), b.getAttribute("aria-pressed")]))
      .toEqual([[false, "false"], [false, "true"]]);
    const generate = screen.getByRole("checkbox", { name: translations.box_guide_auto_generate.zh });
    expect(generate).toBeEnabled();
    expect(generate).not.toBeChecked();
  });

  it("keeps the first seven visibly complete on dual tracks when switching to the white-backed card at patch one", async () => {
    vi.mocked(useLuminaBoxGuided).mockReturnValue(guideState());
    render(<LuminaBoxGuidedCapture />);

    // Unmistakable card-swap transition banner
    const switchBanner = screen.getByTestId("box-guide-card-switch-banner");
    expect(switchBanner).toHaveTextContent("白料测试 · 黑底色卡 7 格已全部测完并保存");
    expect(switchBanner).toHaveTextContent(/换入白料测试 · 白底色卡/);
    expect(switchBanner).toHaveTextContent(/总进度 7\/14，已测数据完好保留/);

    // Current card & patch indicators
    expect(screen.getByText("第 2 / 2 张 · 白料测试 · 白底色卡")).toBeInTheDocument();
    expect(screen.getByText("第 1 / 7 格 · 0.08 mm")).toBeInTheDocument();

    // Both cards remain simultaneously visible in the dual-track progress board
    const progress = within(screen.getByTestId("box-guide-card-progress"));
    const completedTitle = progress.getByText("白料测试 · 黑底色卡");
    expect(completedTitle.closest("[data-complete]")).toHaveAttribute("data-complete", "true");
    expect(completedTitle.parentElement?.querySelector('svg[aria-hidden="true"]')).toBeInTheDocument();
    expect(progress.getByText("白料测试 · 白底色卡").parentElement?.querySelector("svg")).toBeNull();
    expect(progress.getByText("7/7")).toBeInTheDocument();
    expect(progress.getByText("0/7")).toBeInTheDocument();
  });

  it("uses the full fourteen-slot plan when a resumed run contains only the seven missing slots", () => {
    const guide = guideState();
    const remaining = guide.session!.steps.slice(7);
    vi.mocked(useLuminaBoxGuided).mockReturnValue({ ...guide, session: { captureId: "remaining", steps: remaining, index: 0 }, step: remaining[0] });
    render(<LuminaBoxGuidedCapture />);
    const bar = screen.getByRole("progressbar");
    expect(bar).toHaveAttribute("aria-valuenow", "7");
    expect(bar).toHaveAttribute("aria-valuemax", "14");
    expect(screen.getByTestId("box-guide-card-progress")).toHaveTextContent("总进度 7 / 14");
  });

  it("announces one saved slot after a solid reference in a sixteen-step backing pair", () => {
    const guide = guideState();
    const pair = (["W", "K"] as const).map((role): LuminaBoxMaterialDataset => ({
      ...gradientDataset(), name: role, dataset_id: role, selected_capture_ids: {},
      workflow: { kind: "backing_material", material_symbol: role, backing_material_id: role, opposite_material_id: role === "W" ? "K" : "W" },
    }));
    const steps = buildBoxGuideSteps(pair, true);
    vi.mocked(useLuminaBoxGuided).mockReturnValue({ ...guide, datasets: pair, dataset: pair[1],
      session: { captureId: "pair", steps, index: 8 }, step: steps[8] });
    render(<LuminaBoxGuidedCapture />);
    const banner = screen.getByTestId("box-guide-card-switch-banner");
    expect(banner).toHaveTextContent("纯色参考片 1 格已全部测完并保存");
    expect(banner).toHaveTextContent("8/16");
  });

  it("reserves Space for an actionable run when focus is outside interactive controls", () => {
    const guide = guideState();
    vi.mocked(useLuminaBoxGuided).mockReturnValue({ ...guide, session: null, phase: "idle", busy: false });
    const view = render(<><input aria-label="名称" /><button>选择</button><details><summary>详情</summary></details><LuminaBoxGuidedCapture /></>);
    const space = (target: Element) => fireEvent.keyDown(target, { key: " ", code: "Space" });
    expect(space(document.body)).toBe(true);
    vi.mocked(useLuminaBoxGuided).mockReturnValue({ ...guide, phase: "manual" });
    view.rerender(<><input aria-label="名称" /><button>选择</button><details><summary>详情</summary></details><LuminaBoxGuidedCapture /></>);
    for (const target of [screen.getByLabelText("名称"), screen.getByText("选择"), screen.getByText("详情")]) {
      expect(space(target)).toBe(true);
    }
    expect(guide.confirmPosition).not.toHaveBeenCalled();
    expect(space(document.body)).toBe(false);
    expect(guide.confirmPosition).toHaveBeenCalledTimes(1);
  });

  it("reports completion only after both strips are saved and does not show a new first patch", () => {
    vi.mocked(useLuminaBoxGuided).mockReturnValue(guideState(true));
    render(<LuminaBoxGuidedCapture />);
    expect(screen.getByText("本轮采集完成")).toBeInTheDocument();
    expect(screen.getByText("总进度 14 / 14")).toBeInTheDocument();
    expect(within(screen.getByTestId("box-guide-card-progress")).getAllByText("7/7")).toHaveLength(2);
    expect(screen.queryByText("第 1 / 7 格 · 0.08 mm")).not.toBeInTheDocument();
  });

  it("retains all 14 readings on fit failure and allows one-click retry without USB connected", () => {
    const state = guideState();
    for (const step of state.session!.steps) {
      state.dataset!.selected_capture_ids[`material:${step.target.backing}:${step.thickness.toFixed(2)}`] =
        `capture-${step.target.backing}-${step.patchIndex}`;
    }
    state.session!.index = state.session!.steps.length;
    state.phase = "error";
    state.busy = false;
    state.error = "box_guide_fit_failed";
    connection.fresh = false;
    vi.mocked(useLuminaBoxGuided).mockReturnValue(state);
    render(<LuminaBoxGuidedCapture />);

    expect(screen.getByText("全部读数已测完，档案尚未生成")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(/全部数据已安全保留/);
    expect(within(screen.getByTestId("box-guide-card-progress")).getAllByText("7/7")).toHaveLength(2);
    const retryBtn = screen.getByRole("button", { name: "重试生成档案" });
    expect(retryBtn).toBeEnabled();
    expect(screen.getByText(/无需重新插卡或连接标定盒/)).toBeInTheDocument();
    expect(screen.queryByText(/缺口长边朝上/)).not.toBeInTheDocument();

    fireEvent.click(retryBtn);
    expect(state.resume).toHaveBeenCalledTimes(1);
  });

  it("explains auto-capture mode disabled states accurately for disconnected, syncing, and legacy firmware", () => {
    const idleState = () => ({
      ...guideState(false),
      session: null,
      phase: "idle" as const,
      busy: false,
      serial: { status: "disconnected" },
    }) as unknown as ReturnType<typeof useLuminaBoxGuided>;

    // 1) Disconnected: explains connect-to-unlock and does NOT falsely show legacy firmware warning in live readout.
    connection.fresh = false;
    connection.frame = null;
    vi.mocked(useLuminaBoxGuided).mockReturnValue(idleState());
    const view = render(<LuminaBoxGuidedCapture />);
    expect(screen.getByRole("button", { name: "停稳自动记录" })).toBeDisabled();
    expect(screen.getByTestId("box-live-mode-hint")).toHaveTextContent(/连上标定盒后自动解锁/);
    expect(screen.getByTestId("lumina-box-live-readout")).toHaveTextContent(/等待标定盒传回读数/);
    view.unmount();

    // 2) Connected with white-only cal and legacy firmware (live_supported=false): reports exact firmware & black-cal reasons.
    connection.fresh = true;
    connection.frame = { cal: 1, live_supported: false };
    vi.mocked(useLuminaBoxGuided).mockReturnValue({
      ...idleState(),
      serial: { status: "connected" },
    } as unknown as ReturnType<typeof useLuminaBoxGuided>);
    const legacyView = render(<LuminaBoxGuidedCapture />);
    expect(screen.getByRole("button", { name: "停稳自动记录" })).toBeDisabled();
    expect(screen.getByTestId("box-live-mode-hint")).toHaveTextContent(/当前盒子固件暂不支持自动停稳/);
    expect(screen.getByTestId("box-setup-blocked-reason")).toHaveTextContent(/请先完成黑基准校准/);
    legacyView.unmount();

    // 3) Connected with calibrated modern firmware (live_supported=true) -> auto mode enabled, no mode hint.
    connection.fresh = true;
    connection.frame = { cal: 3, live_supported: true };
    vi.mocked(useLuminaBoxGuided).mockReturnValue({
      ...idleState(),
      serial: { status: "connected" },
    } as unknown as ReturnType<typeof useLuminaBoxGuided>);
    const readyView = render(<LuminaBoxGuidedCapture />);
    expect(screen.getByRole("button", { name: "停稳自动记录" })).toBeEnabled();
    expect(screen.queryByTestId("box-live-mode-hint")).not.toBeInTheDocument();
    readyView.unmount();

    // 4) USB syncing -> explains syncing status cleanly.
    vi.mocked(useLuminaBoxGuided).mockReturnValue({
      ...idleState(),
      serial: { status: "connected" },
      usbBusy: true,
    } as unknown as ReturnType<typeof useLuminaBoxGuided>);
    render(<LuminaBoxGuidedCapture />);
    expect(screen.getByRole("button", { name: "停稳自动记录" })).toBeDisabled();
    expect(screen.getByTestId("box-live-mode-hint")).toHaveTextContent(/正在同步标定盒状态/);
  });

  it("automatically remembers and refreshes the newly finished black/white backing pair when capture completes", () => {
    const pairDataset: LuminaBoxMaterialDataset = {
      ...gradientDataset(),
      dataset_id: "pair-white-ds",
      name: "白底 PLA",
      workflow: {
        kind: "backing_material",
        material_symbol: "W",
        backing_material_id: "white-mat-1",
        opposite_material_id: "black-mat-1",
      },
    };
    const running = {
      ...guideState(false),
      dataset: pairDataset,
      datasets: [pairDataset],
      phase: "generating" as const,
      busy: true,
    } as unknown as ReturnType<typeof useLuminaBoxGuided>;
    vi.mocked(useLuminaBoxGuided).mockReturnValue(running);
    const view = render(<LuminaBoxGuidedCapture />);
    expect(setupMock.rememberBackings).not.toHaveBeenCalled();

    vi.mocked(useLuminaBoxGuided).mockReturnValue({
      ...running,
      session: null,
      phase: "done" as const,
      busy: false,
    } as unknown as ReturnType<typeof useLuminaBoxGuided>);
    view.rerender(<LuminaBoxGuidedCapture />);
    expect(setupMock.rememberBackings).toHaveBeenCalledWith("white-mat-1", "black-mat-1");
    expect(setupMock.refresh).toHaveBeenCalledOnce();
  });
});
