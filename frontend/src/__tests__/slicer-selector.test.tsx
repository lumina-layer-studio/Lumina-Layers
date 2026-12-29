import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { launchSlicer } from "../api/slicer";
import { convertGenerate, convertGenerateLargeFormat, fetchExportMaterialSelection } from "../api/converter";
import type { ExportMaterialSelection } from "../api/types";
import { StructureMode } from "../api/types";
import SlicerSelector from "../components/sections/SlicerSelector";
import NativeMaterialSelectionDialog from "../components/ui/NativeMaterialSelectionDialog";
import { I18nProvider } from "../i18n/context";
import { DEFAULT_STATE, useConverterStore } from "../stores/converter";
import type { GeneratedArtifactHandler } from "../stores/converter/types";
import { DEFAULT_SETTINGS, useSettingsStore } from "../stores/settingsStore";
import { useSlicerStore } from "../stores/slicerStore";

const { assertResourceDownloadAvailableMock } = vi.hoisted(() => ({
  assertResourceDownloadAvailableMock: vi.fn(),
}));

vi.unmock("../i18n/context");

vi.mock("../api/converter", async (importOriginal) => ({
  ...await importOriginal<typeof import("../api/converter")>(),
  convertGenerate: vi.fn(),
  convertGenerateLargeFormat: vi.fn(),
  fetchExportMaterialSelection: vi.fn(),
}));

const materialSelection: ExportMaterialSelection = {
  ready: false,
  slicer_id: "OrcaSlicer",
  machine_uid: "snapmaker-u1",
  nozzle_uid: "nozzle:0.4mm",
  device_profile_id: "OrcaSlicer:snapmaker:snapmaker-u1:0.4",
  machine_profile_id: "OrcaSlicer:snapmaker:snapmaker-u1",
  build_plate_uid: "textured-pei-plate",
  build_plates: [{ id: "textured_pei", build_plate_uid: "textured-pei-plate", name: "Textured PEI", compatible: true }],
  materials: [{
    name: "White",
    material_type: "PLA",
    selected_profile_name: null,
    profiles: [{
      name: "Generic PLA",
      vendor: "Generic",
      material_type: "PLA",
      available: true,
      supported_build_plate_uids: ["textured-pei-plate"],
    }],
  }],
  issues: [],
};

const readyMaterialSelection = {
  ...materialSelection,
  ready: true,
  materials: [{ ...materialSelection.materials[0], selected_profile_name: "Generic PLA" }],
};
const confirmMaterialSelection = async () => {
  const dialog = within(await screen.findByRole("dialog"));
  fireEvent.click(dialog.getByRole("combobox", { name: "切片软件耗材预设" }));
  fireEvent.click(await screen.findByRole("option", { name: "Generic PLA" }));
  const confirm = dialog.getByRole("button", { name: "确认并继续生成" });
  await waitFor(() => expect(confirm).toBeEnabled());
  return confirm;
};

vi.mock("../api/client", async () => {
  const actual = await vi.importActual<typeof import("../api/client")>(
    "../api/client",
  );
  return {
    ...actual,
    assertResourceDownloadAvailable: assertResourceDownloadAvailableMock,
  };
});

vi.mock("../api/slicer", () => ({
  detectSlicers: vi.fn().mockResolvedValue({
    slicers: [
      {
        id: "bambu_studio",
        display_name: "Bambu Studio",
        exe_path: "/Applications/Bambu Studio.app",
      },
      {
        id: "orca_slicer",
        display_name: "OrcaSlicer",
        exe_path: "/Applications/OrcaSlicer.app",
      },
    ],
  }),
  launchSlicer: vi.fn().mockResolvedValue({
    status: "success",
    message: "opened",
  }),
  validateCustomSlicerPath: vi.fn(),
}));

describe("SlicerSelector settings linkage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useSettingsStore.setState({
      ...DEFAULT_SETTINGS,
      slicerSoftware: "OrcaSlicer",
      lastSlicerId: "bambu_studio",
    });
    useSlicerStore.setState({
      slicers: [
        {
          id: "bambu_studio",
          display_name: "Bambu Studio",
          exe_path: "/Applications/Bambu Studio.app",
        },
        {
          id: "orca_slicer",
          display_name: "OrcaSlicer",
          exe_path: "/Applications/OrcaSlicer.app",
        },
      ],
      selectedSlicerId: "bambu_studio",
      isDetecting: false,
      isLaunching: false,
      isValidatingCustomPath: false,
      launchMessage: null,
      customPathMessage: null,
      customPathError: null,
      error: null,
      detectSlicers: vi.fn().mockResolvedValue(undefined),
    });
    assertResourceDownloadAvailableMock.mockReset();
  });

  describe("material confirmation", () => {
    beforeEach(() => {
      useConverterStore.getState().cancelNativeMaterialSelection();
      useConverterStore.setState({
        ...DEFAULT_STATE,
        source_version: "legacy",
        lut_name: "legacy-lut",
        sessionId: "material-confirmation",
      });
      vi.mocked(fetchExportMaterialSelection).mockReset();
      vi.mocked(convertGenerate).mockReset();
      vi.mocked(convertGenerateLargeFormat).mockReset();
      vi.spyOn(useSettingsStore.getState(), "syncToBackend").mockResolvedValue();
    });

    afterEach(() => vi.restoreAllMocks());

    it.each([
      { language: "zh", materialIndex: undefined, confirm: "确认并继续生成", reason: "已选用 5 个耗材槽位，当前机型最多支持 4 个。请减少耗材数量、关闭镀层或更换机型。" },
      { language: "en", materialIndex: null, confirm: "Confirm and continue", reason: "This print uses 5 filament slots. The selected printer supports up to 4. Use fewer filaments, turn off coating, or choose another printer." },
    ] as const)("explains the global capacity error in $language", ({ language, materialIndex, confirm, reason }) => {
      useSettingsStore.setState({ language });
      useConverterStore.setState({
        nativeMaterialSelectionAction: "generate",
        nativeMaterialSelection: {
          ...materialSelection,
          issues: [{
            code: "tool_capacity_exceeded",
            material_index: materialIndex,
            message: "Selected 5 material slots for 4 physical tools",
          }],
        },
      });

      render(<I18nProvider><NativeMaterialSelectionDialog /></I18nProvider>);

      const dialog = within(screen.getByRole("dialog"));
      expect(dialog.getByRole("alert")).toHaveTextContent(reason);
      expect(dialog.getByRole("button", { name: confirm })).toBeDisabled();
    });

    it.each([
      { language: "zh", reason: "已选用 24 个耗材槽位，当前机型最多支持 23 个。" },
      { language: "en", reason: "This print uses 24 filament slots. The selected printer supports up to 23." },
    ] as const)("shows the external AMS capacity and selected slot count in $language", ({ language, reason }) => {
      useSettingsStore.setState({ language });
      useConverterStore.setState({
        nativeMaterialSelectionAction: "generate",
        nativeMaterialSelection: {
          ...materialSelection,
          issues: [{
            code: "tool_capacity_exceeded",
            material_index: null,
            message: "Selected 24 material slots for a capacity of 23 with external AMS",
          }],
        },
      });

      render(<I18nProvider><NativeMaterialSelectionDialog /></I18nProvider>);

      expect(screen.getByRole("alert")).toHaveTextContent(reason);
    });

    it.each([
      { code: "native_material_ambiguous", material_name: "White" },
      { code: "native_material_unavailable", material_name: "White", material_type: " " },
      { code: "native_material_plate_incompatible", material_name: "White", build_plate_uid: "" },
      { code: "native_material_selection_invalid", material_name: "" },
    ] as const)("shows a complete fallback for $code without its required fields", (issue) => {
      useConverterStore.setState({
        nativeMaterialSelection: { ...materialSelection, issues: [{ ...issue, message: "SDK error" }] },
      });
      render(<I18nProvider><NativeMaterialSelectionDialog /></I18nProvider>);
      expect(screen.getByRole("alert")).toHaveTextContent(
        "当前耗材配置未通过检查。请检查耗材预设、打印板和机型设置后重试。",
      );
    });

    it.each(["during preflight", "before confirmation"] as const)(
      "invalidates a slicer launch when split backing is enabled %s",
      async (when) => {
        useConverterStore.setState({
          separate_backing: false, backingOutput: "separate_project", structure_mode: StructureMode.SINGLE_SIDED,
        });
        let finishPreflight!: (selection: ExportMaterialSelection) => void;
        vi.mocked(fetchExportMaterialSelection)
          .mockReturnValueOnce(new Promise((resolve) => { finishPreflight = resolve; }))
          .mockResolvedValue(readyMaterialSelection);
        vi.mocked(convertGenerate).mockResolvedValue({
          status: "ok", message: "ZIP ready", download_url: "/api/files/split-backing",
        });
        const { submitFullPipeline } = useConverterStore.getState();
        render(
          <I18nProvider>
            <SlicerSelector threemfDiskPath={null} downloadUrl={null} canSubmit onAutoGenerate={submitFullPipeline} />
            <NativeMaterialSelectionDialog />
          </I18nProvider>,
        );
        fireEvent.click(screen.getByRole("button", { name: "生成并在 OrcaSlicer 中打开" }));
        let confirm: HTMLElement | undefined;
        if (when === "before confirmation") {
          await act(async () => finishPreflight(materialSelection));
          confirm = await confirmMaterialSelection();
        }
        await act(async () => useConverterStore.getState().setSeparateBacking(true));
        if (confirm) {
          await act(async () => fireEvent.click(confirm));
        } else {
          await act(async () => finishPreflight(readyMaterialSelection));
        }
        expect(screen.queryByRole("dialog")).toBeNull();
        expect(convertGenerate).not.toHaveBeenCalled();
        expect(launchSlicer).not.toHaveBeenCalled();
      },
    );

    it.each([
      ["no slicer", "confirm"], ["menu", "confirm"], ["large format", "confirm"],
      ["split backing", "confirm"], ["menu", "cancel"], ["menu", "failed"],
    ] as const)("resumes a %s download only after successful generation (%s)", async (entry, outcome) => {
      const largeFormat = entry === "large format";
      const splitBacking = entry === "split backing";
      if (entry !== "menu") useSlicerStore.setState({ slicers: [], selectedSlicerId: null });
      useConverterStore.setState({
        largeFormatEnabled: largeFormat,
        separate_backing: splitBacking,
        backingOutput: splitBacking ? "separate_project" : "same_project",
        structure_mode: StructureMode.SINGLE_SIDED,
      });
      vi.mocked(fetchExportMaterialSelection)
        .mockResolvedValueOnce(materialSelection)
        .mockResolvedValue(readyMaterialSelection);
      const downloadUrl = "/api/files/generated-output";
      const response = { status: "ok", message: "Export ready", download_url: downloadUrl };
      vi.mocked(convertGenerate).mockResolvedValue(response);
      vi.mocked(convertGenerateLargeFormat).mockResolvedValue({
        ...response, tile_count: 2, grid_rows: 1, grid_cols: 2, warnings: [],
      });
      if (outcome === "failed") vi.mocked(convertGenerate).mockRejectedValueOnce(new Error("Generation failed"));
      assertResourceDownloadAvailableMock.mockResolvedValue(undefined);
      const clickDownload = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
      const { submitFullPipeline } = useConverterStore.getState();
      render(
        <I18nProvider>
          <SlicerSelector threemfDiskPath={null} downloadUrl={null} canSubmit largeFormat={largeFormat || splitBacking}
            onAutoGenerate={submitFullPipeline} onArtifactAction={vi.fn()} />
          <NativeMaterialSelectionDialog />
        </I18nProvider>,
      );
      if (entry === "menu") fireEvent.click(screen.getByRole("button", { name: "切换切片软件列表" }));
      const action = entry === "menu" ? "生成并下载 3MF" : largeFormat || splitBacking ? "生成并下载 ZIP" : "生成并下载";
      fireEvent.click(screen.getByRole("button", { name: action }));
      const dialog = within(await screen.findByRole("dialog"));
      expect(clickDownload).not.toHaveBeenCalled();
      if (outcome === "cancel") {
        fireEvent.click(dialog.getByRole("button", { name: "取消生成" }));
        expect(convertGenerate).not.toHaveBeenCalled();
      } else {
        const confirm = await confirmMaterialSelection();
        await act(async () => fireEvent.click(confirm));
        expect(largeFormat ? convertGenerateLargeFormat : convertGenerate).toHaveBeenCalledOnce();
      }
      if (outcome === "confirm") {
        expect(assertResourceDownloadAvailableMock).toHaveBeenCalledExactlyOnceWith(downloadUrl);
        expect(clickDownload).toHaveBeenCalledOnce();
      } else {
        await act(async () => { await submitFullPipeline(); });
        expect(useConverterStore.getState().downloadUrl).toBe(downloadUrl);
        expect(clickDownload).not.toHaveBeenCalled();
      }
      expect(launchSlicer).not.toHaveBeenCalled();
    });

    it.each(["confirm", "cancel", "failed"] as const)("handles %s without opening a stale artifact", async (outcome) => {
      useSettingsStore.setState({ language: "zh" });
      const readySelection = {
        ...materialSelection,
        ready: true,
        materials: [{ ...materialSelection.materials[0], selected_profile_name: "Generic PLA" }],
      };
      vi.mocked(fetchExportMaterialSelection)
        .mockResolvedValueOnce(materialSelection)
        .mockResolvedValue(readySelection);
      vi.mocked(convertGenerate).mockResolvedValue({
        status: "ok",
        message: "Model generated",
        download_url: "/api/files/confirmed-model",
      });
      if (outcome === "failed") {
        vi.mocked(convertGenerate).mockRejectedValueOnce(new Error("Generation failed"));
      }
      const { submitFullPipeline } = useConverterStore.getState();
      const onArtifactAction = vi.fn();

      render(
        <I18nProvider>
          <SlicerSelector
            threemfDiskPath={null}
            downloadUrl={null}
            canSubmit
            onAutoGenerate={submitFullPipeline}
            onArtifactAction={onArtifactAction}
          />
          <NativeMaterialSelectionDialog />
        </I18nProvider>,
      );

      fireEvent.click(screen.getByRole("button", { name: "生成并在 OrcaSlicer 中打开" }));
      const dialog = within(await screen.findByRole("dialog"));
      expect(launchSlicer).not.toHaveBeenCalled();
      if (outcome === "cancel") {
        fireEvent.click(dialog.getByRole("button", { name: "取消生成" }));
        expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
        expect(convertGenerate).not.toHaveBeenCalled();
      } else {
        fireEvent.click(dialog.getByRole("combobox", { name: "切片软件耗材预设" }));
        fireEvent.click(await screen.findByRole("option", { name: "Generic PLA" }));
        const confirm = dialog.getByRole("button", { name: "确认并继续生成" });
        await waitFor(() => expect(confirm).toBeEnabled());
        act(() => useSlicerStore.setState({ selectedSlicerId: "bambu_studio" }));
        fireEvent.click(confirm);
        await waitFor(() => expect(useConverterStore.getState().isGenerating).toBe(false));
        expect(convertGenerate).toHaveBeenCalledOnce();
      }

      if (outcome === "confirm") {
        expect(launchSlicer).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
          slicer_id: "orca_slicer",
          download_url: "/api/files/confirmed-model",
        }));
        expect(onArtifactAction).toHaveBeenCalledOnce();
      } else {
        await act(async () => { await submitFullPipeline(); });
        expect(useConverterStore.getState().downloadUrl).toBe("/api/files/confirmed-model");
        expect(launchSlicer).not.toHaveBeenCalled();
        expect(onArtifactAction).not.toHaveBeenCalled();
      }
    });

    const coolPlate = { id: "cool", build_plate_uid: "cool-plate", name: "Cool Plate", compatible: false };
    const texturedPlate = { id: "textured_pei", build_plate_uid: "textured-pei-plate", name: "Textured PEI", compatible: true };
    const smoothPlate = { id: "smooth", build_plate_uid: "smooth-plate", name: "Smooth PEI", compatible: true };

    async function openGenerateMaterialDialog(): Promise<void> {
      const { submitFullPipeline } = useConverterStore.getState();
      render(
        <I18nProvider>
          <SlicerSelector threemfDiskPath={null} downloadUrl={null} canSubmit onAutoGenerate={submitFullPipeline} />
          <NativeMaterialSelectionDialog />
        </I18nProvider>,
      );
      fireEvent.click(screen.getByRole("button", { name: "生成并下载" }));
      await screen.findByRole("dialog");
    }

    it("syncs the selected plate after a refresh changes build_plate_uid and re-enables confirm", async () => {
      useSlicerStore.setState({ slicers: [], selectedSlicerId: null });
      const opened = {
        ...readyMaterialSelection,
        ready: false,
        materials: materialSelection.materials,
        build_plates: [texturedPlate, smoothPlate],
      };
      const refreshed = {
        ...readyMaterialSelection,
        build_plate_uid: "smooth-plate",
        build_plates: [texturedPlate, smoothPlate],
      };
      vi.mocked(fetchExportMaterialSelection)
        .mockResolvedValueOnce(opened)
        .mockResolvedValueOnce(refreshed);
      await openGenerateMaterialDialog();
      const dialog = within(screen.getByRole("dialog"));
      expect(dialog.getByRole("button", { name: "确认并继续生成" })).toBeDisabled();
      await act(async () => {
        await useConverterStore.getState().refreshNativeMaterialSelection({ White: "Generic PLA" }, "textured_pei");
      });
      await waitFor(() => expect(dialog.getByRole("combobox", { name: "兼容打印板" })).toHaveTextContent("Smooth PEI"));
      expect(dialog.getByRole("button", { name: "确认并继续生成" })).toBeEnabled();
    });

    it("falls back to the first compatible plate when the default plate is incompatible", async () => {
      useSlicerStore.setState({ slicers: [], selectedSlicerId: null });
      const opened = {
        ...readyMaterialSelection,
        ready: false,
        build_plate_uid: "cool-plate",
        materials: materialSelection.materials,
        build_plates: [coolPlate, texturedPlate],
      };
      const refreshed = {
        ...readyMaterialSelection,
        build_plates: [{ ...coolPlate, compatible: false }, texturedPlate],
      };
      vi.mocked(fetchExportMaterialSelection)
        .mockResolvedValueOnce(opened)
        .mockResolvedValueOnce(refreshed);
      await openGenerateMaterialDialog();
      const dialog = within(screen.getByRole("dialog"));
      await waitFor(() => expect(fetchExportMaterialSelection).toHaveBeenCalledTimes(2));
      expect(vi.mocked(fetchExportMaterialSelection).mock.calls[1][1]).toEqual(
        expect.objectContaining({ build_plate_id: "textured_pei" }),
      );
      await waitFor(() => expect(dialog.getByRole("combobox", { name: "兼容打印板" })).toHaveTextContent("Textured PEI"));
      expect(dialog.getByRole("button", { name: "确认并继续生成" })).toBeEnabled();
    });

    it("keeps confirm disabled and explains when every build plate is incompatible", async () => {
      useSlicerStore.setState({ slicers: [], selectedSlicerId: null });
      vi.mocked(fetchExportMaterialSelection).mockResolvedValue({
        ...materialSelection,
        build_plates: [
          { ...texturedPlate, compatible: false },
          { ...smoothPlate, compatible: false },
        ],
      });
      await openGenerateMaterialDialog();
      const dialog = within(screen.getByRole("dialog"));
      expect(dialog.getByRole("button", { name: "确认并继续生成" })).toBeDisabled();
      expect(dialog.getAllByText("当前耗材预设组合没有共同兼容的打印板。请调整耗材预设或设备后重试。")).toHaveLength(1);
      expect(fetchExportMaterialSelection).toHaveBeenCalledOnce();
    });

    it("resyncs the selected plate when a refresh keeps the same build_plate_uid", async () => {
      useSlicerStore.setState({ slicers: [], selectedSlicerId: null });
      const opened = {
        ...readyMaterialSelection,
        ready: false,
        materials: materialSelection.materials,
        build_plates: [texturedPlate, smoothPlate],
      };
      const readyOnTextured = {
        ...readyMaterialSelection,
        build_plates: [texturedPlate, smoothPlate],
      };
      vi.mocked(fetchExportMaterialSelection)
        .mockResolvedValueOnce(opened)
        .mockResolvedValueOnce(readyOnTextured)
        .mockResolvedValueOnce({ ...readyOnTextured });
      await openGenerateMaterialDialog();
      const dialog = within(screen.getByRole("dialog"));
      const confirm = await confirmMaterialSelection();
      expect(confirm).toBeEnabled();
      fireEvent.click(dialog.getByRole("combobox", { name: "兼容打印板" }));
      fireEvent.click(await screen.findByRole("option", { name: "Smooth PEI" }));
      await waitFor(() => expect(dialog.getByRole("combobox", { name: "兼容打印板" })).toHaveTextContent("Textured PEI"));
      expect(dialog.getByRole("button", { name: "确认并继续生成" })).toBeEnabled();
    });

    it.each([
      { language: "zh" as const, generate: "生成并下载", plateLabel: "兼容打印板", shown: "纹理PEI打印板", option: "工程材料打印板", hidden: "Engineering Plate" },
      { language: "en" as const, generate: "Generate & Download", plateLabel: "Compatible build plate", shown: "Textured PEI", option: "Engineering Plate", hidden: "工程材料打印板" },
    ])("shows $language build plate names without changing the submitted plate id", async ({ language, generate, plateLabel, shown, option, hidden }) => {
      useSettingsStore.setState({ language });
      useSlicerStore.setState({ slicers: [], selectedSlicerId: null });
      const namedPlates = [
        { ...texturedPlate, display_name_zh: "纹理PEI打印板" },
        { id: "engineering", build_plate_uid: "engineering-plate", name: "Engineering Plate", display_name_zh: "工程材料打印板", compatible: true },
      ];
      vi.mocked(fetchExportMaterialSelection)
        .mockResolvedValueOnce({
          ...readyMaterialSelection,
          ready: false,
          materials: materialSelection.materials,
          build_plates: namedPlates,
        })
        .mockResolvedValue({
          ...readyMaterialSelection,
          build_plate_uid: "engineering-plate",
          build_plates: namedPlates,
        });
      const { submitFullPipeline } = useConverterStore.getState();
      render(
        <I18nProvider>
          <SlicerSelector threemfDiskPath={null} downloadUrl={null} canSubmit onAutoGenerate={submitFullPipeline} />
          <NativeMaterialSelectionDialog />
        </I18nProvider>,
      );
      fireEvent.click(screen.getByRole("button", { name: generate }));
      const dialog = within(await screen.findByRole("dialog"));
      expect(dialog.getByRole("combobox", { name: plateLabel })).toHaveTextContent(shown);
      expect(dialog.queryByText(hidden)).not.toBeInTheDocument();
      fireEvent.click(dialog.getByRole("combobox", { name: plateLabel }));
      fireEvent.click(await screen.findByRole("option", { name: option }));
      await waitFor(() => expect(vi.mocked(fetchExportMaterialSelection).mock.calls.at(-1)?.[1]).toEqual(
        expect.objectContaining({ build_plate_id: "engineering" }),
      ));
      useSettingsStore.setState({ language: "zh" });
    });

    it("does not refresh again when the default plate is already compatible", async () => {
      useSlicerStore.setState({ slicers: [], selectedSlicerId: null });
      vi.mocked(fetchExportMaterialSelection)
        .mockResolvedValueOnce(materialSelection)
        .mockResolvedValue(readyMaterialSelection);
      await openGenerateMaterialDialog();
      expect(fetchExportMaterialSelection).toHaveBeenCalledOnce();
      const confirm = await confirmMaterialSelection();
      expect(confirm).toBeEnabled();
      expect(fetchExportMaterialSelection).toHaveBeenCalledTimes(2);
    });

    it("keeps confirm disabled while a plate refresh is in flight and enables it afterwards", async () => {
      useSlicerStore.setState({ slicers: [], selectedSlicerId: null });
      let finishRefresh!: (selection: ExportMaterialSelection) => void;
      const opened = {
        ...readyMaterialSelection,
        ready: false,
        materials: materialSelection.materials,
        build_plates: [texturedPlate, smoothPlate],
      };
      const readyOnTextured = {
        ...readyMaterialSelection,
        build_plates: [texturedPlate, smoothPlate],
      };
      vi.mocked(fetchExportMaterialSelection)
        .mockResolvedValueOnce(opened)
        .mockResolvedValueOnce(readyOnTextured)
        .mockReturnValueOnce(new Promise((resolve) => { finishRefresh = resolve; }));
      await openGenerateMaterialDialog();
      const dialog = within(screen.getByRole("dialog"));
      const confirm = await confirmMaterialSelection();
      expect(confirm).toBeEnabled();
      fireEvent.click(dialog.getByRole("combobox", { name: "兼容打印板" }));
      fireEvent.click(await screen.findByRole("option", { name: "Smooth PEI" }));
      expect(dialog.getByRole("button", { name: "确认并继续生成" })).toBeDisabled();
      expect(dialog.getByText("正在检查耗材预设和打印板兼容性…")).toBeVisible();
      await act(async () => finishRefresh({
        ...readyMaterialSelection,
        build_plate_uid: "smooth-plate",
        build_plates: [texturedPlate, smoothPlate],
      }));
      await waitFor(() => expect(dialog.getByRole("button", { name: "确认并继续生成" })).toBeEnabled());
      expect(dialog.getByRole("combobox", { name: "兼容打印板" })).toHaveTextContent("Smooth PEI");
    });
  });

  it.each([
    { state: "source not ready", canSubmit: false, isDetecting: false, isLaunching: false, disabled: true },
    { state: "detecting slicers", canSubmit: true, isDetecting: true, isLaunching: false, disabled: true },
    { state: "launching slicer", canSubmit: true, isDetecting: false, isLaunching: true, disabled: true },
    { state: "ready", canSubmit: true, isDetecting: false, isLaunching: false, disabled: false },
  ])("keeps the action visible while $state", ({ canSubmit, isDetecting, isLaunching, disabled }) => {
    useSlicerStore.setState({ isDetecting, isLaunching });
    render(
      <I18nProvider>
        <SlicerSelector
          threemfDiskPath="/tmp/calibration.3mf"
          downloadUrl="/api/files/calibration"
          canSubmit={canSubmit}
          onAutoGenerate={async () => "/tmp/calibration.3mf"}
        />
      </I18nProvider>,
    );

    const action = screen.getByRole("button", { name: "在 OrcaSlicer 中打开" });
    const menu = screen.getByRole("button", { name: "切换切片软件列表" });
    expect(action).toBeVisible();
    if (disabled) {
      expect(action).toBeDisabled();
      expect(menu).toBeDisabled();
      fireEvent.click(action);
      expect(vi.mocked(launchSlicer)).not.toHaveBeenCalled();
    } else {
      expect(action).toBeEnabled();
      expect(menu).toBeEnabled();
    }
  });

  it("prevents a second generation while the first is pending", async () => {
    let finishGeneration!: (value: string | null) => void;
    const onAutoGenerate = vi.fn(() => new Promise<string | null>((resolve) => {
      finishGeneration = resolve;
    }));
    render(
      <I18nProvider>
        <SlicerSelector
          threemfDiskPath={null}
          downloadUrl={null}
          canSubmit
          onAutoGenerate={onAutoGenerate}
        />
      </I18nProvider>,
    );

    const action = screen.getByRole("button", { name: "生成并在 OrcaSlicer 中打开" });
    const menu = screen.getByRole("button", { name: "切换切片软件列表" });
    expect(action).toBeEnabled();
    fireEvent.click(action);
    expect(action).toBeDisabled();
    expect(menu).toBeDisabled();
    fireEvent.click(action);
    expect(onAutoGenerate).toHaveBeenCalledOnce();

    await act(async () => finishGeneration(null));

    expect(action).toBeEnabled();
    expect(menu).toBeEnabled();
  });

  it("prefers the slicer selected in settings over stale selectedSlicerId", async () => {
    render(
      <I18nProvider>
        <SlicerSelector
          threemfDiskPath="/tmp/calibration.3mf"
          downloadUrl="/api/files/calibration"
          canSubmit
          onAutoGenerate={async () => "/tmp/calibration.3mf"}
        />
      </I18nProvider>,
    );

    const openButton = screen.getByRole("button", {
      name: "在 OrcaSlicer 中打开",
    });
    expect(openButton).toBeInTheDocument();
  });

  it("shows the active logo on the action and each detected logo in the menu", async () => {
    render(
      <I18nProvider>
        <SlicerSelector
          threemfDiskPath="/tmp/calibration.3mf"
          downloadUrl="/api/files/calibration"
          canSubmit
          onAutoGenerate={async () => "/tmp/calibration.3mf"}
        />
      </I18nProvider>,
    );

    const openButton = screen.getByRole("button", {
      name: "在 OrcaSlicer 中打开",
    });
    expect(
      within(openButton).getByTestId("slicer-logo-OrcaSlicer"),
    ).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole("button", { name: "切换切片软件列表" }),
    );

    expect(
      within(screen.getByRole("option", { name: "Bambu Studio" })).getByTestId(
        "slicer-logo-BambuStudio",
      ),
    ).toBeInTheDocument();
    expect(
      within(screen.getByRole("option", { name: /OrcaSlicer/ })).getByTestId(
        "slicer-logo-OrcaSlicer",
      ),
    ).toBeInTheDocument();
  });

  it("centers launch progress and hides the original logo and label", () => {
    useSlicerStore.setState({ isLaunching: true });

    render(
      <I18nProvider>
        <SlicerSelector
          threemfDiskPath="/tmp/calibration.3mf"
          downloadUrl="/api/files/calibration"
          canSubmit
          onAutoGenerate={async () => "/tmp/calibration.3mf"}
        />
      </I18nProvider>,
    );

    const openButton = screen.getByRole("button", {
      name: "在 OrcaSlicer 中打开",
    });
    expect(openButton).toHaveAttribute("aria-busy", "true");
    expect(openButton.querySelectorAll(".animate-spin")).toHaveLength(1);
    expect(within(openButton).getByTestId("slicer-logo-image").closest(".invisible")).toHaveAttribute("aria-hidden", "true");
  });

  it("does not fall back to Bambu Studio when the settings slicer is missing", async () => {
    useSlicerStore.setState({
      slicers: [
        {
          id: "bambu_studio",
          display_name: "Bambu Studio",
          exe_path: "/Applications/Bambu Studio.app",
        },
      ],
      selectedSlicerId: "bambu_studio",
    });

    render(
      <I18nProvider>
        <SlicerSelector
          threemfDiskPath="/tmp/calibration.3mf"
          downloadUrl="/api/files/calibration"
          canSubmit
          onAutoGenerate={async () => "/tmp/calibration.3mf"}
        />
      </I18nProvider>,
    );

    expect(
      screen.getByText("未检测到 OrcaSlicer，仍可下载 3MF 文件后手动打开。"),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "在 Bambu Studio 中打开" }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "下载 3MF" })).toBeInTheDocument();
  });

  it("auto-selects installed OrcaSlicer instead of graying out when default Bambu Studio is absent", async () => {
    useSettingsStore.setState({
      ...DEFAULT_SETTINGS,
      slicerSoftware: "BambuStudio",
      lastSlicerId: "",
    });
    useSlicerStore.setState({
      slicers: [
        {
          id: "orca_slicer",
          display_name: "OrcaSlicer",
          exe_path: "/Applications/OrcaSlicer.app",
        },
      ],
      selectedSlicerId: null,
    });

    render(
      <I18nProvider>
        <SlicerSelector
          threemfDiskPath="/tmp/calibration.3mf"
          downloadUrl="/api/files/calibration"
          canSubmit
          onAutoGenerate={async () => "/tmp/calibration.3mf"}
        />
      </I18nProvider>,
    );

    const openButton = screen.getByRole("button", {
      name: "在 OrcaSlicer 中打开",
    });
    expect(openButton).toBeEnabled();
    expect(openButton.className).not.toContain("bg-slate-600");
    expect(
      screen.queryByText(/未检测到 Bambu Studio/),
    ).not.toBeInTheDocument();
    await waitFor(() => {
      expect(useSlicerStore.getState().selectedSlicerId).toBe("orca_slicer");
    });
    expect(useSettingsStore.getState().slicerSoftware).toBe("BambuStudio");
    fireEvent.click(openButton);
    await waitFor(() => {
      expect(launchSlicer).toHaveBeenCalledWith(
        expect.objectContaining({ slicer_id: "orca_slicer" }),
      );
    });
  });

  it.each([
    { isDetecting: false, largeFormat: false, hintCount: 1 },
    { isDetecting: true, largeFormat: false, hintCount: 0 },
    { isDetecting: false, largeFormat: true, hintCount: 0 },
  ])("shows one relevant missing-slicer hint (detecting=$isDetecting, ZIP=$largeFormat)", ({ isDetecting, largeFormat, hintCount }) => {
    useSlicerStore.setState({ slicers: [], selectedSlicerId: null, isDetecting });
    render(
      <I18nProvider>
        <SlicerSelector
          threemfDiskPath={null}
          downloadUrl={null}
          canSubmit
          largeFormat={largeFormat}
          onAutoGenerate={async () => null}
        />
      </I18nProvider>,
    );

    expect(screen.queryAllByText(/未检测到/)).toHaveLength(hintCount);
    if (hintCount) {
      expect(screen.getByRole("status")).toHaveTextContent(
        "未检测到 OrcaSlicer，仍可下载 3MF 文件后手动打开。",
      );
      expect(screen.getByRole("button", { name: "生成并下载" })).toBeEnabled();
    }
  });

  it("launches with an explicit settings-linked slicer id", async () => {
    await useSlicerStore
      .getState()
      .launchSlicer("/tmp/calibration.3mf", "orca_slicer");

    expect(vi.mocked(launchSlicer)).toHaveBeenCalledWith(expect.objectContaining({
      slicer_id: "orca_slicer",
      file_path: "/tmp/calibration.3mf",
    }));
  });

  it.each([
    { downloadUrl: "/api/files/calibration?download=1#file", threemfDiskPath: null },
    { downloadUrl: null, threemfDiskPath: "C:\\Lumina\\output\\Calibration #2.3MF" },
    { downloadUrl: null, threemfDiskPath: "/tmp/Calibration #2.3MF" },
  ])("opens a 3MF from $downloadUrl $threemfDiskPath", async ({ downloadUrl, threemfDiskPath }) => {
    const onAutoGenerate = vi.fn(async () => null);

    render(
      <I18nProvider>
        <SlicerSelector
          threemfDiskPath={threemfDiskPath}
          downloadUrl={downloadUrl}
          canSubmit
          onAutoGenerate={onAutoGenerate}
        />
      </I18nProvider>,
    );

    fireEvent.click(
      screen.getByRole("button", { name: "在 OrcaSlicer 中打开" }),
    );

    await waitFor(() => {
      expect(vi.mocked(launchSlicer)).toHaveBeenCalledWith(expect.objectContaining({
        slicer_id: "orca_slicer",
        ...(downloadUrl ? { download_url: downloadUrl } : { file_path: threemfDiskPath }),
      }));
    });
    expect(onAutoGenerate).not.toHaveBeenCalled();
  });

  it.each([
    { source: "/api/files/bundle", format: "zip" },
    { source: "/tmp/model.stl", format: "3mf" },
  ] as const)("rejects $source returned for a pending slicer launch", async ({ source, format }) => {
    const onArtifactAction = vi.fn();
    const onAutoGenerate = vi.fn(async (onGenerated?: GeneratedArtifactHandler) => {
      onGenerated?.(source, format);
    });
    render(
      <I18nProvider>
        <SlicerSelector threemfDiskPath={null} downloadUrl={null} canSubmit
          onAutoGenerate={onAutoGenerate} onArtifactAction={onArtifactAction} />
      </I18nProvider>,
    );
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "生成并在 OrcaSlicer 中打开" }));
    });
    expect(onAutoGenerate).toHaveBeenCalledOnce();
    expect(launchSlicer).not.toHaveBeenCalled();
    expect(onArtifactAction).not.toHaveBeenCalled();
  });

  it("does not clean up the converter session when a direct 3MF download is expired", async () => {
    assertResourceDownloadAvailableMock.mockRejectedValueOnce(
      new Error("The requested resource was not found or has expired."),
    );
    useSlicerStore.setState({
      slicers: [],
      selectedSlicerId: null,
    });
    const onArtifactAction = vi.fn();
    const anchorClick = vi.fn();
    const originalCreateElement = document.createElement.bind(document);
    const createElementSpy = vi
      .spyOn(document, "createElement")
      .mockImplementation((tagName: string, options?: ElementCreationOptions) => {
        if (tagName.toLowerCase() === "a") {
          return {
            href: "",
            download: "",
            click: anchorClick,
          } as unknown as HTMLAnchorElement;
        }
        return originalCreateElement(tagName, options);
      });

    try {
      render(
        <I18nProvider>
          <SlicerSelector
            threemfDiskPath="/tmp/model.3mf"
            downloadUrl="/api/files/expired-model"
            canSubmit
            onAutoGenerate={async () => "/tmp/model.3mf"}
            onArtifactAction={onArtifactAction}
          />
        </I18nProvider>,
      );

      fireEvent.click(screen.getByRole("button", { name: "下载 3MF" }));

      expect(
        await screen.findByText(
          /The requested resource was not found or has expired\./,
        ),
      ).toBeInTheDocument();
      expect(assertResourceDownloadAvailableMock).toHaveBeenCalledWith(
        "/api/files/expired-model",
      );
      expect(anchorClick).not.toHaveBeenCalled();
      expect(onArtifactAction).not.toHaveBeenCalled();
    } finally {
      createElementSpy.mockRestore();
    }
  });

  it("shows a readable message when direct 3MF download validation cannot reach the server", async () => {
    assertResourceDownloadAvailableMock.mockRejectedValueOnce(
      new Error("The request did not receive a server response. Make sure the Lumina backend is running, check the network connection, and try again."),
    );
    useSlicerStore.setState({
      slicers: [],
      selectedSlicerId: null,
    });
    const onArtifactAction = vi.fn();
    const anchorClick = vi.fn();
    const originalCreateElement = document.createElement.bind(document);
    const createElementSpy = vi
      .spyOn(document, "createElement")
      .mockImplementation((tagName: string, options?: ElementCreationOptions) => {
        if (tagName.toLowerCase() === "a") {
          return {
            href: "",
            download: "",
            click: anchorClick,
          } as unknown as HTMLAnchorElement;
        }
        return originalCreateElement(tagName, options);
      });

    try {
      render(
        <I18nProvider>
          <SlicerSelector
            threemfDiskPath="/tmp/model.3mf"
            downloadUrl="/api/files/model"
            canSubmit
            onAutoGenerate={async () => "/tmp/model.3mf"}
            onArtifactAction={onArtifactAction}
          />
        </I18nProvider>,
      );

      fireEvent.click(screen.getByRole("button", { name: "下载 3MF" }));

      expect(
        await screen.findByText(
          "The request did not receive a server response. Make sure the Lumina backend is running, check the network connection, and try again.",
        ),
      ).toBeInTheDocument();
      expect(screen.queryByText(/Failed to fetch/)).not.toBeInTheDocument();
      expect(assertResourceDownloadAvailableMock).toHaveBeenCalledWith(
        "/api/files/model",
      );
      expect(anchorClick).not.toHaveBeenCalled();
      expect(onArtifactAction).not.toHaveBeenCalled();
    } finally {
      createElementSpy.mockRestore();
    }
  });

  it("normalizes raw HTTP status text from direct 3MF download validation", async () => {
    assertResourceDownloadAvailableMock.mockRejectedValueOnce(
      new Error("Request failed with status code 500"),
    );
    useSlicerStore.setState({
      slicers: [],
      selectedSlicerId: null,
    });
    const onArtifactAction = vi.fn();
    const anchorClick = vi.fn();
    const originalCreateElement = document.createElement.bind(document);
    const createElementSpy = vi
      .spyOn(document, "createElement")
      .mockImplementation((tagName: string, options?: ElementCreationOptions) => {
        if (tagName.toLowerCase() === "a") {
          return {
            href: "",
            download: "",
            click: anchorClick,
          } as unknown as HTMLAnchorElement;
        }
        return originalCreateElement(tagName, options);
      });

    try {
      render(
        <I18nProvider>
          <SlicerSelector
            threemfDiskPath="/tmp/model.3mf"
            downloadUrl="/api/files/model"
            canSubmit
            onAutoGenerate={async () => "/tmp/model.3mf"}
            onArtifactAction={onArtifactAction}
          />
        </I18nProvider>,
      );

      fireEvent.click(screen.getByRole("button", { name: "下载 3MF" }));

      expect(
        await screen.findByText("服务器发生内部错误。请稍后重试；如果问题持续，请提交反馈。"),
      ).toBeInTheDocument();
      expect(
        screen.queryByText(/Request failed with status code 500/i),
      ).not.toBeInTheDocument();
      expect(assertResourceDownloadAvailableMock).toHaveBeenCalledWith(
        "/api/files/model",
      );
      expect(anchorClick).not.toHaveBeenCalled();
      expect(onArtifactAction).not.toHaveBeenCalled();
    } finally {
      createElementSpy.mockRestore();
    }
  });

  it("cleans up only after a direct 3MF download URL validates successfully", async () => {
    assertResourceDownloadAvailableMock.mockResolvedValueOnce(undefined);
    useSlicerStore.setState({
      slicers: [],
      selectedSlicerId: null,
    });
    const onArtifactAction = vi.fn();
    const anchorClick = vi.fn();
    const anchor = {
      href: "",
      download: "",
      click: anchorClick,
    } as unknown as HTMLAnchorElement;
    const originalCreateElement = document.createElement.bind(document);
    const createElementSpy = vi
      .spyOn(document, "createElement")
      .mockImplementation((tagName: string, options?: ElementCreationOptions) => {
        if (tagName.toLowerCase() === "a") {
          return anchor;
        }
        return originalCreateElement(tagName, options);
      });

    try {
      render(
        <I18nProvider>
          <SlicerSelector
            threemfDiskPath="/tmp/model.3mf"
            downloadUrl="/api/files/model"
            canSubmit
            onAutoGenerate={async () => "/tmp/model.3mf"}
            onArtifactAction={onArtifactAction}
          />
        </I18nProvider>,
      );

      fireEvent.click(screen.getByRole("button", { name: "下载 3MF" }));

      await waitFor(() => {
        expect(assertResourceDownloadAvailableMock).toHaveBeenCalledWith(
          "/api/files/model",
        );
      });
      expect(anchor.href).toBe("/api/files/model");
      expect(anchor.download).toBe("");
      expect(anchorClick).toHaveBeenCalledOnce();
      expect(onArtifactAction).toHaveBeenCalledOnce();
    } finally {
      createElementSpy.mockRestore();
    }
  });

  describe("dropdown download entry with a detected slicer", () => {
    function stubAnchor() {
      const anchorClick = vi.fn();
      const anchor = { href: "", download: "", click: anchorClick } as unknown as HTMLAnchorElement;
      const originalCreateElement = document.createElement.bind(document);
      const spy = vi
        .spyOn(document, "createElement")
        .mockImplementation((tagName: string, options?: ElementCreationOptions) =>
          tagName.toLowerCase() === "a" ? anchor : originalCreateElement(tagName, options),
        );
      return { anchor, anchorClick, restore: () => spy.mockRestore() };
    }

    it("generates first and then downloads when no 3MF exists yet", async () => {
      assertResourceDownloadAvailableMock.mockResolvedValueOnce(undefined);
      const onAutoGenerate = vi.fn(async (onGenerated?: GeneratedArtifactHandler) => {
        onGenerated?.("/api/files/fresh-model", "3mf");
      });
      const onArtifactAction = vi.fn();
      const { anchor, anchorClick, restore } = stubAnchor();

      try {
        render(
          <I18nProvider>
            <SlicerSelector
              threemfDiskPath={null}
              downloadUrl={null}
              canSubmit
              onAutoGenerate={onAutoGenerate}
              onArtifactAction={onArtifactAction}
            />
          </I18nProvider>,
        );

        fireEvent.click(screen.getByRole("button", { name: "切换切片软件列表" }));
        const entry = screen.getByRole("button", { name: "生成并下载 3MF" });
        expect(entry).toBeEnabled();
        fireEvent.click(entry);

        await waitFor(() => expect(anchorClick).toHaveBeenCalledOnce());
        expect(onAutoGenerate).toHaveBeenCalledOnce();
        expect(anchor.href).toBe("/api/files/fresh-model");
        expect(vi.mocked(launchSlicer)).not.toHaveBeenCalled();
        expect(onArtifactAction).toHaveBeenCalledOnce();
      } finally {
        restore();
      }
    });

    it("downloads the existing 3MF without regenerating", async () => {
      assertResourceDownloadAvailableMock.mockResolvedValueOnce(undefined);
      const onAutoGenerate = vi.fn(async () => null);
      const { anchor, anchorClick, restore } = stubAnchor();

      try {
        render(
          <I18nProvider>
            <SlicerSelector
              threemfDiskPath={null}
              downloadUrl="/api/files/model"
              canSubmit
              onAutoGenerate={onAutoGenerate}
              onArtifactAction={vi.fn()}
            />
          </I18nProvider>,
        );

        fireEvent.click(screen.getByRole("button", { name: "切换切片软件列表" }));
        fireEvent.click(screen.getByRole("button", { name: "下载 3MF" }));

        await waitFor(() => expect(anchorClick).toHaveBeenCalledOnce());
        expect(anchor.href).toBe("/api/files/model");
        expect(onAutoGenerate).not.toHaveBeenCalled();
      } finally {
        restore();
      }
    });

    it("stays disabled while the image or source is not ready", () => {
      render(
        <I18nProvider>
          <SlicerSelector
            threemfDiskPath={null}
            downloadUrl={null}
            canSubmit={false}
            onAutoGenerate={async () => null}
          />
        </I18nProvider>,
      );

      expect(screen.getByRole("button", { name: "切换切片软件列表" })).toBeDisabled();
    });
  });
});
