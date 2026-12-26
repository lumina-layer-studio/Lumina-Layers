import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useConverterStore } from "../../stores/converter";
import { buildLayerImagesSourceKey } from "../../stores/converter/store";
import * as converterApi from "../../api/converter";
import ActionBar from "../sections/ActionBar";
import { getProjectWorkspace } from "../../plate/workspace";
import type { ObjectDocument } from "../../plate/types";
import type { GeneratedArtifactHandler } from "../../stores/converter/types";
import { translations } from "../../i18n/translations";
import { useSettingsStore } from "../../stores/settingsStore";

import * as i18n from "../../i18n/context";

let capturedSlicerSelectorProps: Record<string, unknown> | null = null;

// Mock child components with complex dependencies
vi.mock("../sections/BedSizeSelector", () => ({
  default: () => <div data-testid="bed-size-selector" />,
}));

vi.mock("../sections/SlicerSelector", () => ({
  default: (props: Record<string, unknown>) => {
    capturedSlicerSelectorProps = props;
    return <div data-testid="slicer-selector" />;
  },
}));

vi.mock("../ui/CanvasPreviewSurface", () => ({
  default: () => <div data-testid="canvas-preview-surface-mock" />,
}));

function makeFile(name: string, type = "image/png"): File {
  return new File(["dummy"], name, { type });
}

describe("ActionBar — auto batch mode", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    capturedSlicerSelectorProps = null;
    useSettingsStore.setState({ autoReplaceGradientBanding: false, custom3mfTemplateId: null });
    useConverterStore.setState({
      projectSettings: null,
      batchMode: false,
      batchFiles: [],
      batchLoading: false,
      batchResult: null,
      imageFile: null,
      modelSurfaceEnabled: false,
      source_version: "legacy",
      lut_name: "",
      nativeBrandGroups: [],
      nativeBrandGroupsLoading: false,
      selectedNativeBrandKey: "",
      selectedNativeDbNames: [],
      isLoading: false,
      isGenerating: false,
      replacePreviewLoading: false,
      contentCommitStatus: "committed",
      error: null,
      previewImageUrl: null,
      previewBaseImageUrl: null,
      sessionId: null,
      layerImages: [],
      layerImagesLoading: false,
      layerImagesSourceKey: null,
      layerImagesExpiredSourceKey: null,
      fetchLayerImages: vi.fn(),
      modelUrl: null,
      threemfDiskPath: null,
      downloadUrl: null,
      generateWarnings: [],
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  // --- SingleMode (batchFiles empty → batchMode false) ---

  it("exposes the automatic gradient setting next to preview for material workflows", () => {
    useConverterStore.setState({ source_version: "material" });
    useSettingsStore.setState({ autoReplaceGradientBanding: true });
    render(<ActionBar />);
    const toggle = screen.getByRole("switch", { name: translations["settings.auto_replace_gradient_heading"].zh });
    expect(toggle).toBeChecked();
    expect(screen.getByText(translations.action_auto_gradient_hint.zh)).toBeInTheDocument();
    fireEvent.click(toggle);
    expect(useSettingsStore.getState().autoReplaceGradientBanding).toBe(false);
    expect(toggle).not.toBeChecked();
  });

  it("blocks output and layer thumbnails while preview postprocessing is running", () => {
    useConverterStore.setState({
      source_version: "material", selectedMaterialDirNames: ["test/white"],
      imageFile: makeFile("gradient.png"), sessionId: "processing",
      previewImageUrl: "/api/files/intermediate.png", isLoading: true,
    });
    useSettingsStore.setState({ autoReplaceGradientBanding: true });
    render(<ActionBar />);
    expect(capturedSlicerSelectorProps?.canSubmit).toBe(false);
    expect(useConverterStore.getState().fetchLayerImages).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: translations.recipe_export_btn.zh })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: translations.recipe_export_sidecar_btn.zh })).not.toBeInTheDocument();
  });

  it("shows preview and output actions without a standalone generate button in SingleMode", () => {
    useConverterStore.setState({ batchMode: false, batchFiles: [] });
    render(<ActionBar />);
    expect(screen.getByText("预览")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "生成" })).not.toBeInTheDocument();
    expect(screen.getByTestId("slicer-selector")).toBeInTheDocument();
    expect(screen.queryByText("批量生成")).not.toBeInTheDocument();
  });

  it("shows a mandatory manual-adjustment warning for a generated wipe tower conflict", () => {
    useConverterStore.setState({
      downloadUrl: "/api/files/model.3mf",
      generateWarnings: ["wipe_tower_manual_adjustment_required"],
    });

    render(<ActionBar />);

    expect(screen.getByText("打印前请手动检查摆放")).toBeInTheDocument();
    expect(
      screen.getByText(/模型尺寸、原生工艺和擦料塔均已保留/),
    ).toBeInTheDocument();
  });

  it.each(["zh", "en"] as const)("shows the fine-layer notice alongside the layout warning in %s", (language) => {
    vi.spyOn(i18n, "useI18n").mockReturnValue({
      lang: language,
      t: (key) => translations[key]?.[language] ?? key,
    });
    useConverterStore.setState({
      downloadUrl: "/api/files/fine.3mf",
      generateWarnings: ["anycubic_save_copy_fine_layer_notice", "wipe_tower_manual_adjustment_required"],
    });
    render(<ActionBar />);
    expect(screen.getByText(translations.anycubic_save_copy_fine_layer_notice[language])).toBeInTheDocument();
    expect(screen.getByText(translations.wipe_tower_manual_adjustment_warning[language])).toBeInTheDocument();
  });

  it.each(["zh", "en"] as const)("renders localized stepped-roof coating alignment warning with deviation and recommendations in %s", (language) => {
    vi.spyOn(i18n, "useI18n").mockReturnValue({
      lang: language,
      t: (key) => translations[key]?.[language] ?? key,
    });
    useConverterStore.setState({
      downloadUrl: "/api/files/stepped.3mf",
      generateWarnings: [
        "coating_stepped_roof_alignment_conflict:target=0.14;deviation=+0.02;recommended=0.12,0.16",
      ],
    });
    render(<ActionBar />);
    expect(
      screen.getByText(translations.coating_stepped_roof_alignment_warning_title[language]),
    ).toBeInTheDocument();
    expect(screen.getByText(/0\.14 mm/)).toBeInTheDocument();
    expect(screen.getByText(/\+0\.02 mm/)).toBeInTheDocument();
    expect(screen.getByText(/0\.12 mm \/ 0\.16 mm/)).toBeInTheDocument();
  });

  it.each(["zh", "en"] as const)(
    "hides single-mode generateWarnings banners while batchMode is active in %s",
    (language) => {
      vi.spyOn(i18n, "useI18n").mockReturnValue({
        lang: language,
        t: (key) => translations[key]?.[language] ?? key,
      });
      useConverterStore.setState({
        batchMode: true,
        batchFiles: [makeFile("a.png"), makeFile("b.png")],
        lut_name: "test_lut",
        downloadUrl: "/api/files/batch.3mf",
        generateWarnings: [
          "coating_stepped_roof_alignment_conflict:target=0.14;deviation=+0.02;recommended=0.12,0.16",
          "wipe_tower_manual_adjustment_required",
          "anycubic_save_copy_fine_layer_notice",
        ],
        batchResult: {
          status: "ok",
          message: "done",
          download_url: "/api/files/batch.3mf",
          preview_3d_url: null,
          preview_items: [],
          results: [
            { filename: "a.png", status: "success" },
            { filename: "b.png", status: "success" },
          ],
          warnings: [],
        },
      });

      render(<ActionBar />);

      expect(
        screen.queryByText(translations.coating_stepped_roof_alignment_warning_title[language]),
      ).not.toBeInTheDocument();
      expect(
        screen.queryByText(translations.wipe_tower_manual_adjustment_title[language]),
      ).not.toBeInTheDocument();
      expect(
        screen.queryByText(translations.anycubic_save_copy_fine_layer_notice[language]),
      ).not.toBeInTheDocument();
      expect(screen.queryByText(/\+0\.02 mm/)).not.toBeInTheDocument();
    },
  );

  it.each(["zh", "en"] as const)(
    "clears stale single-mode coating warnings across single 0.14 mm -> batch 0.16 mm -> batch 0.18 mm in %s",
    async (language) => {
      vi.spyOn(i18n, "useI18n").mockReturnValue({
        lang: language,
        t: (key) => translations[key]?.[language] ?? key,
      });
      const initial = useConverterStore.getInitialState();
      vi.spyOn(converterApi, "fetchExportMaterialSelection").mockResolvedValue({
        ready: true,
        machine_profile_id: "bambu_p1s",
        build_plate_id: "textured_pei",
        plates: [],
        materials: [],
        external_spool_materials: [],
      } as never);
      const convertGenerateSpy = vi.spyOn(converterApi, "convertGenerate").mockResolvedValueOnce({
        status: "ok",
        message: "generated",
        download_url: "/api/files/single-014.3mf",
        warnings: [
          "coating_stepped_roof_alignment_conflict:target=0.14;deviation=+0.02;recommended=0.12,0.16",
        ],
      });
      const convertBatchSpy = vi
        .spyOn(converterApi, "convertBatch")
        .mockResolvedValueOnce({
          status: "ok",
          message: "batch 0.16 ok",
          download_url: "/api/files/batch-016.3mf",
          preview_3d_url: null,
          preview_items: [],
          results: [
            { filename: "step-1.png", status: "success" },
            { filename: "step-2.png", status: "success" },
          ],
          warnings: [],
        })
        .mockResolvedValueOnce({
          status: "ok",
          message: "batch 0.18 ok",
          download_url: "/api/files/batch-018.3mf",
          preview_3d_url: null,
          preview_items: [],
          results: [
            { filename: "step-1.png", status: "success" },
            { filename: "step-2.png", status: "success" },
          ],
          warnings: [
            {
              code: "coating_stepped_roof_alignment_conflict:target=0.18;deviation=-0.02;recommended=0.16,0.20",
              message: "stepped roof coating alignment conflict",
            },
          ],
        });

      useSettingsStore.setState({
        enableCompletionNotifications: false,
      });
      useConverterStore.setState({
        batchMode: false,
        batchFiles: [],
        batchResult: null,
        imageFile: makeFile("step-1.png"),
        imagePreviewUrl: null,
        sessionId: "session-stepped-014",
        source_version: "legacy",
        lut_name: "test_lut",
        enable_coating: true,
        coating_height_mm: 0.14,
        enable_relief: false,
        enable_cloisonne: false,
        puzzleEnabled: false,
        largeFormatEnabled: false,
        downloadUrl: null,
        generateWarnings: [],
        submitGenerate: initial.submitGenerate,
        submitBatch: initial.submitBatch,
        handleFilesSelect: initial.handleFilesSelect,
        setCoatingHeightMm: initial.setCoatingHeightMm,
      });

      const { container } = render(<ActionBar />);

      // Step 1: Single generation at 0.14 mm produces +0.02 mm warning
      await act(async () => {
        await useConverterStore.getState().submitGenerate();
      });

      expect(convertGenerateSpy).toHaveBeenCalledOnce();
      expect(
        screen.getAllByText(translations.coating_stepped_roof_alignment_warning_title[language]),
      ).toHaveLength(1);
      expect(container.textContent).toContain("0.14 mm");
      expect(container.textContent).toContain("+0.02 mm");
      expect(container.textContent).toContain("0.12 mm / 0.16 mm");

      // Step 2: Add second image -> enters batchMode, change coating to 0.16 mm, run batch generation -> 0 warnings
      act(() => {
        useConverterStore.getState().handleFilesSelect([makeFile("step-2.png")]);
        useConverterStore.getState().setCoatingHeightMm(0.16);
      });
      expect(useConverterStore.getState().batchMode).toBe(true);
      expect(useConverterStore.getState().generateWarnings).toEqual([]);

      await act(async () => {
        await useConverterStore.getState().submitBatch();
      });

      expect(convertBatchSpy).toHaveBeenCalledTimes(1);
      expect(convertBatchSpy.mock.calls[0]?.[1]).toMatchObject({ coating_height_mm: 0.16 });
      expect(useConverterStore.getState().generateWarnings).toEqual([]);
      expect(
        screen.queryByText(translations.coating_stepped_roof_alignment_warning_title[language]),
      ).not.toBeInTheDocument();
      expect(container.textContent).not.toContain("+0.02 mm");
      expect(container.textContent).not.toContain("0.14 mm");
      expect(container.textContent).not.toContain("0.12 mm / 0.16 mm");

      // Step 3: Change coating to 0.18 mm, run batch generation -> only current -0.02 mm warning, never old +0.02 mm
      act(() => {
        useConverterStore.getState().setCoatingHeightMm(0.18);
      });

      await act(async () => {
        await useConverterStore.getState().submitBatch();
      });

      expect(convertBatchSpy).toHaveBeenCalledTimes(2);
      expect(convertBatchSpy.mock.calls[1]?.[1]).toMatchObject({ coating_height_mm: 0.18 });
      expect(useConverterStore.getState().generateWarnings).toEqual([]);
      expect(
        screen.getAllByText(translations.coating_stepped_roof_alignment_warning_title[language]),
      ).toHaveLength(1);
      expect(container.textContent).toContain("0.18 mm");
      expect(container.textContent).toContain("-0.02 mm");
      expect(container.textContent).toContain("0.16 mm / 0.20 mm");
      expect(container.textContent).not.toContain("+0.02 mm");
      expect(container.textContent).not.toContain("0.14 mm");
    },
  );

  // --- BatchMode (batchFiles has items → batchMode true) ---

  it("shows batch generate button and hides preview/generate when batchFiles has items", () => {
    useConverterStore.setState({
      batchMode: true,
      batchFiles: [makeFile("a.png"), makeFile("b.png")],
      lut_name: "test_lut",
    });
    render(<ActionBar />);
    expect(screen.getByText("批量生成")).toBeInTheDocument();
    expect(screen.queryByText("预览")).not.toBeInTheDocument();
    expect(screen.queryByText("生成")).not.toBeInTheDocument();
  });

  // --- Auto-maintained batchMode via handleFilesSelect ---

  it("auto-enters BatchMode via handleFilesSelect with multiple files", () => {
    // Start from empty state
    useConverterStore.setState({ batchMode: false, batchFiles: [], imageFile: null });

    // Use handleFilesSelect to add multiple files (auto-sets batchMode)
    useConverterStore.getState().handleFilesSelect([makeFile("a.png"), makeFile("b.png")]);

    const state = useConverterStore.getState();
    expect(state.batchMode).toBe(true);
    expect(state.batchFiles).toHaveLength(2);

    render(<ActionBar />);
    expect(screen.getByText("批量生成")).toBeInTheDocument();
    expect(screen.queryByText("预览")).not.toBeInTheDocument();
  });

  // --- Disabled conditions ---

  it("offers the built-in print configuration for this project when batch mode inherits a custom template", () => {
    useSettingsStore.setState({ custom3mfTemplateId: "saved-single-image-template" });
    useConverterStore.setState({
      batchMode: true,
      batchFiles: [makeFile("a.png"), makeFile("b.png")],
      lut_name: "test_lut",
    });
    render(<ActionBar />);

    const generate = screen.getByRole("button", { name: "批量生成" });
    expect(generate).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "本工程改用内置配置" }));

    expect(useConverterStore.getState().projectSettings?.custom3mfTemplateId).toBeNull();
    expect(useSettingsStore.getState().custom3mfTemplateId).toBe("saved-single-image-template");
    expect(generate).toBeEnabled();
  });

  it("disables batch generate button when batchFiles is empty", () => {
    useConverterStore.setState({
      batchMode: true,
      batchFiles: [],
      lut_name: "test_lut",
    });
    render(<ActionBar />);
    const btn = screen.getByText("批量生成").closest("button")!;
    expect(btn).toBeDisabled();
  });

  it("disables batch generate button when lut_name is empty", () => {
    useConverterStore.setState({
      batchMode: true,
      batchFiles: [makeFile("a.png")],
      lut_name: "",
    });
    render(<ActionBar />);
    const btn = screen.getByText("批量生成").closest("button")!;
    expect(btn).toBeDisabled();
  });

  it("disables batch generate button when batchLoading is true", () => {
    useConverterStore.setState({
      batchMode: true,
      batchFiles: [makeFile("a.png")],
      lut_name: "test_lut",
      batchLoading: true,
    });
    render(<ActionBar />);
    const btn = screen.getByText("批量生成").closest("button")!;
    expect(btn).toBeDisabled();
  });

  it("shows a source-only hint after an image is uploaded but legacy LUT is still missing", () => {
    useConverterStore.setState({
      batchMode: false,
      batchFiles: [],
      imageFile: makeFile("uploaded.png"),
      source_version: "legacy",
      lut_name: "",
    });

    render(<ActionBar />);

    expect(screen.getByText("请先选择 LUT")).toBeInTheDocument();
    expect(screen.queryByText("请先上传图片并选择 LUT")).not.toBeInTheDocument();
    expect(screen.getByText("预览").closest("button")).toBeDisabled();
  });

  // --- Enabled condition ---

  it("enables batch generate button when files exist and lut_name is set", () => {
    useConverterStore.setState({
      batchMode: true,
      batchFiles: [makeFile("a.png")],
      lut_name: "test_lut",
      batchLoading: false,
    });
    render(<ActionBar />);
    const btn = screen.getByText("批量生成").closest("button")!;
    expect(btn).not.toBeDisabled();
  });

  it("disables the output action and explains why while large format and model texture are both on", () => {
    useConverterStore.setState({
      imageFile: makeFile("art.png"),
      lut_name: "test_lut",
      sessionId: "conflict-session",
      largeFormatEnabled: true,
      modelSurfaceEnabled: false,
    });
    const { rerender } = render(<ActionBar />);
    expect(capturedSlicerSelectorProps?.canSubmit).toBe(true);
    expect(
      screen.queryByText(translations.large_format_model_surface_conflict.zh),
    ).not.toBeInTheDocument();

    act(() => {
      useConverterStore.setState({ modelSurfaceEnabled: true });
    });
    rerender(<ActionBar />);

    expect(capturedSlicerSelectorProps?.canSubmit).toBe(false);
    expect(
      screen.getByText(translations.large_format_model_surface_conflict.zh),
    ).toBeInTheDocument();
  });

  it("enables batch generate button for material archive source without a legacy LUT", () => {
    useConverterStore.setState({
      batchMode: true,
      batchFiles: [makeFile("a.png")],
      source_version: "material",
      lut_name: "",
      selectedMaterialDirNames: ["brand/red", "brand/white"],
      materialLayerCount: 7,
      materialLayerHeightMm: 0.06,
      batchLoading: false,
    });

    render(<ActionBar />);

    const btn = screen.getByText("批量生成").closest("button")!;
    expect(btn).not.toBeDisabled();
  });

  it("enables batch generate button for native reverse LUT source without a legacy LUT", () => {
    useConverterStore.setState({
      batchMode: true,
      batchFiles: [makeFile("a.png")],
      source_version: "native",
      lut_name: "",
      selectedNativeBrandKey: "bambulab_pla",
      selectedNativeDbNames: ["DB-A", "DB-B"],
      color_layers: 5,
      layer_height_mm: 0.08,
      nativeBrandGroups: [
        {
          brand_key: "bambulab_pla",
          material_type: "PLA",
          vendor: "Bambu Lab",
          display_name: "Bambu PLA",
          db_options: [
            { name: "DB-A", path: "/DB-A.json", color_mode: "8-Color Max" },
            { name: "DB-B", path: "/DB-B.json", color_mode: "8-Color Max" },
          ],
          default_db_names: ["DB-A", "DB-B"],
          supported_modes: [{ color_layers: 5, layer_height_mm: 0.08 }],
        },
      ],
      batchLoading: false,
    } as never);

    render(<ActionBar />);

    const btn = screen.getByText("批量生成").closest("button")!;
    expect(btn).not.toBeDisabled();
  });

  it("shows source-specific batch hints when material or native source is incomplete", () => {
    useConverterStore.setState({
      batchMode: true,
      batchFiles: [makeFile("a.png")],
      source_version: "material",
      lut_name: "",
      selectedMaterialDirNames: [],
    });
    const { rerender } = render(<ActionBar />);
    expect(screen.getByText("请先添加图片并选择耗材")).toBeInTheDocument();

    useConverterStore.setState({
      source_version: "native",
      selectedNativeBrandKey: "",
      selectedNativeDbNames: [],
      nativeBrandGroups: [],
    });
    rerender(<ActionBar />);
    expect(screen.getByText("请先添加图片并选择品牌和数据库")).toBeInTheDocument();
  });

  it("generates the single 3MF through the output action without a standalone generate button", async () => {
    const submitFullPipeline = vi.fn(async () => {
      useConverterStore.setState({ downloadUrl: "/api/files/single-model" });
      return "/api/files/single-model";
    });
    useConverterStore.setState({
      imageFile: makeFile("art.png"),
      lut_name: "test_lut",
      submitFullPipeline,
    });

    render(<ActionBar />);

    expect(capturedSlicerSelectorProps?.canSubmit).toBe(true);
    const onAutoGenerate = capturedSlicerSelectorProps?.onAutoGenerate as
      (onGenerated?: GeneratedArtifactHandler) => Promise<string | null>;
    const onGenerated = vi.fn();
    await expect(onAutoGenerate(onGenerated)).resolves.toBe("/api/files/single-model");
    expect(submitFullPipeline).toHaveBeenCalledExactlyOnceWith(onGenerated);
  });

  it("reuses the slicer-open action for batch merged 3MF generation", async () => {
    const submitBatch = vi.fn(async () => {
      useConverterStore.setState({ downloadUrl: "/api/files/batch-merged" });
    });
    const submitFullPipeline = vi.fn();
    useConverterStore.setState({
      batchMode: true,
      batchFiles: [makeFile("a.png"), makeFile("b.png")],
      lut_name: "test_lut",
      batchLoading: false,
      largeFormatEnabled: true,
      submitBatch,
      submitFullPipeline,
    });

    render(<ActionBar />);

    expect(capturedSlicerSelectorProps?.canSubmit).toBe(true);
    expect(capturedSlicerSelectorProps?.largeFormat).toBe(false);
    const onAutoGenerate = capturedSlicerSelectorProps?.onAutoGenerate as
      | ((onGenerated?: GeneratedArtifactHandler) => Promise<string | null>)
      | undefined;
    expect(onAutoGenerate).toBeTypeOf("function");

    const onGenerated = vi.fn();
    await expect(onAutoGenerate!(onGenerated)).resolves.toBe("/api/files/batch-merged");
    expect(submitBatch).toHaveBeenCalledExactlyOnceWith(onGenerated);
    expect(submitFullPipeline).not.toHaveBeenCalled();
  });

  it("routes a placed studio plate to the portal and forwards its generated artifact callback", async () => {
    const workspace = getProjectWorkspace();
    const original = workspace.project.getState().document;
    const portal = document.createElement("div");
    document.body.append(portal);
    const exportPlate = vi.spyOn(workspace, "exportPlate").mockImplementation(async (onGenerated) => {
      onGenerated?.("/api/files/whole-plate", "3mf");
      return {
        downloadUrl: "/api/files/whole-plate", threemfDiskPath: null,
        preview3dUrl: null, warnings: [], projectId: original.id,
        projectEpoch: 0, plateSignature: "", objectGenerations: {},
      };
    });
    const submitFullPipeline = vi.fn();
    try {
      workspace.project.setState({
        document: { ...original, objects: [{ id: "plate-object", placement: "plate" } as ObjectDocument] },
      });
      useConverterStore.setState({ largeFormatEnabled: true, submitFullPipeline });
      render(<ActionBar studioMode outputContainer={portal} />);
      expect(portal).toContainElement(screen.getByTestId("slicer-selector"));
      expect(capturedSlicerSelectorProps?.largeFormat).toBe(false);
      const onAutoGenerate = capturedSlicerSelectorProps?.onAutoGenerate as
        (onGenerated?: GeneratedArtifactHandler) => Promise<string | null>;
      const onGenerated = vi.fn();
      await expect(onAutoGenerate(onGenerated)).resolves.toBe("/api/files/whole-plate");
      expect(exportPlate).toHaveBeenCalledExactlyOnceWith(onGenerated);
      expect(onGenerated).toHaveBeenCalledExactlyOnceWith("/api/files/whole-plate", "3mf");
      expect(submitFullPipeline).not.toHaveBeenCalled();
    } finally {
      act(() => workspace.project.setState({ document: original }));
      portal.remove();
    }
  });

  it("offers a retained ZIP for download after leaving large-format mode", () => {
    useConverterStore.setState({
      imageFile: makeFile("art.png"),
      lut_name: "test_lut",
      largeFormatEnabled: false,
      downloadUrl: "/api/files/retained-zip",
      downloadFormat: "zip",
    });

    render(<ActionBar />);

    expect(capturedSlicerSelectorProps?.largeFormat).toBe(true);
  });

  it("enables preview and automatic output before a native bundle session exists even when lut_name is empty", () => {
    useConverterStore.setState({
      batchMode: false,
      batchFiles: [],
      imageFile: makeFile("native.png"),
      source_version: "native",
      lut_name: "",
      selectedNativeBrandKey: "bambulab_pla",
      selectedNativeDbNames: ["DB-A", "DB-B"],
      nativeBrandGroups: [
        {
          brand_key: "bambulab_pla",
          material_type: "PLA",
          vendor: "Bambu Lab",
          display_name: "Bambu PLA",
          db_options: [
            { name: "DB-A", path: "/DB-A.json", color_mode: "8-Color Max" },
            { name: "DB-B", path: "/DB-B.json", color_mode: "8-Color Max" },
          ],
          default_db_names: ["DB-A", "DB-B"],
          supported_modes: [{ color_layers: 5, layer_height_mm: 0.08 }],
        },
      ],
    } as never);

    render(<ActionBar />);

    const previewBtn = screen.getByText("预览").closest("button")!;
    expect(previewBtn).not.toBeDisabled();
    expect(screen.queryByRole("button", { name: "生成" })).not.toBeInTheDocument();
    expect(capturedSlicerSelectorProps?.canSubmit).toBe(true);
  });

  // --- BatchResultSummary ---

  it("shows BatchResultSummary when batchResult is not null", () => {
    useConverterStore.setState({
      batchMode: true,
      batchFiles: [makeFile("a.png")],
      lut_name: "test_lut",
      batchResult: {
        status: "ok",
        message: "done",
        download_url: "/output/batch.3mf",
        preview_3d_url: null,
        preview_items: [],
        results: [{ filename: "a.png", status: "success" }],
        warnings: [],
      },
    });
    const { container } = render(<ActionBar />);
    // BatchResultSummary renders — text is split across child elements
    const text = container.textContent ?? "";
    expect(text).toContain("成功");
    expect(text).toContain("总计");
    expect(screen.getByLabelText("下载批量 3MF")).toBeInTheDocument();
  });

  it("does not show BatchResultSummary when batchResult is null", () => {
    useConverterStore.setState({
      batchMode: true,
      batchFiles: [makeFile("a.png")],
      lut_name: "test_lut",
      batchResult: null,
    });
    render(<ActionBar />);
    expect(screen.queryByText(/成功.*总计/)).not.toBeInTheDocument();
  });

  it.each([null, "/api/files/puzzle-overlay.png"])(
    "keeps preview and print actions without duplicate project actions (puzzle overlay: %s)",
    (puzzleOverlayUrl) => {
      useConverterStore.setState({
        imageFile: makeFile("preview.png"),
        lut_name: "test_lut",
        sessionId: "session-1",
        previewImageUrl: "/api/files/preview.png",
        previewBaseImageUrl: "/api/files/preview-base.png",
        puzzleOverlayUrl,
      });

      render(<ActionBar />);

      expect(screen.queryByTestId("canvas-preview-surface-mock")).not.toBeInTheDocument();
      expect(screen.queryByTestId("action-hover-inspector")).not.toBeInTheDocument();
      expect(screen.getByText(translations.action_preview.zh).closest("button")).toBeEnabled();
      expect(screen.queryByRole("button", { name: translations.action_view_layers.zh })).not.toBeInTheDocument();
      expect(screen.queryByText(translations.recipe_export_btn.zh)).not.toBeInTheDocument();
      expect(screen.queryByText(translations.recipe_export_sidecar_btn.zh)).not.toBeInTheDocument();
      expect(screen.getByTestId("bed-size-selector")).toBeInTheDocument();
      expect(screen.getByTestId("slicer-selector")).toBeInTheDocument();
    },
  );

  it("refetches layer images when the 2D preview changes within the same session", async () => {
    const fetchLayerImages = vi.fn();

    useConverterStore.setState({
      batchMode: false,
      imageFile: makeFile("preview.png"),
      lut_name: "test_lut",
      sessionId: "session-1",
      previewImageUrl: "/api/files/preview-a.png",
      previewBaseImageUrl: "/api/files/preview-a.png",
      layerImages: [{ layer_index: 0, name: "Layer 1", url: "/api/files/layer-a" }],
      layerImagesLoading: false,
      layerImagesOpen: true,
      fetchLayerImages,
    });
    useConverterStore.setState({
      layerImagesSourceKey: buildLayerImagesSourceKey(useConverterStore.getState()),
    });

    render(<ActionBar />);

    expect(fetchLayerImages).not.toHaveBeenCalled();

    act(() => {
      useConverterStore.setState({
        previewImageUrl: "/api/files/preview-b.png",
        previewBaseImageUrl: "/api/files/preview-b.png",
      });
    });

    await waitFor(() => {
      expect(fetchLayerImages).toHaveBeenCalledWith(
        buildLayerImagesSourceKey(useConverterStore.getState()),
      );
    });
  });

  it("replaces broken images with a rerun-preview hint after a 404, and recovers with a new preview", async () => {
    const request = vi.spyOn(converterApi, "fetchLayerImages")
      .mockRejectedValueOnce({ isAxiosError: true, response: { status: 404 } })
      .mockResolvedValueOnce({ session_id: "fresh-session", layers: [{ layer_index: 0, name: "New layer", url: "/api/files/new" }] });
    useConverterStore.setState({
      imageFile: makeFile("preview.png"), lut_name: "colors", sessionId: "old-session",
      previewImageUrl: "/api/files/base", previewBaseImageUrl: "/api/files/base",
      layerImagesOpen: true, fetchLayerImages: useConverterStore.getInitialState().fetchLayerImages,
      layerImages: [{ layer_index: 0, name: "Layer 1", url: "/api/files/stale" }],
    });
    useConverterStore.setState({ layerImagesSourceKey: buildLayerImagesSourceKey(useConverterStore.getState()) });
    render(<ActionBar />);
    const thumbnail = screen.getByRole("img");
    fireEvent.error(thumbnail);
    fireEvent.error(thumbnail);
    expect(await screen.findByText(translations.action_layer_session_expired.zh)).toBeVisible();
    expect(screen.queryByRole("img")).toBeNull();
    expect(request).toHaveBeenCalledExactlyOnceWith("old-session");
    act(() => useConverterStore.setState({ sessionId: "fresh-session" }));
    await waitFor(() => expect(screen.getByRole("img")).toHaveAttribute("src", "/api/files/new"));
    expect(screen.queryByText(translations.action_layer_session_expired.zh)).toBeNull();
    expect(request).toHaveBeenCalledTimes(2);
  });

  it("recovers concurrent missing thumbnails once and can recover again after a successful refresh", async () => {
    const fetchLayerImages = vi.fn();
    useConverterStore.setState({
      batchMode: false, imageFile: makeFile("preview.png"), lut_name: "test_lut",
      sessionId: "session-file-expired", previewBaseImageUrl: "/api/files/base",
      previewImageUrl: "/api/files/base", layerImagesOpen: true,
      layerImages: [{ layer_index: 0, name: "Optical layer 1", url: "/api/files/expired" }],
      fetchLayerImages,
    });
    const key = buildLayerImagesSourceKey(useConverterStore.getState());
    useConverterStore.setState({ layerImagesSourceKey: key });
    render(<ActionBar />);
    const thumbnail = screen.getByRole("img");
    fireEvent.error(thumbnail);
    fireEvent.error(thumbnail);
    expect(fetchLayerImages).toHaveBeenCalledExactlyOnceWith(key);
    act(() => useConverterStore.setState({
      layerImages: [{ layer_index: 0, name: "Optical layer 1", url: "/api/files/replacement" }],
    }));
    const replacement = screen.getByRole("img");
    fireEvent.load(replacement);
    fireEvent.error(replacement);
    expect(fetchLayerImages).toHaveBeenCalledTimes(2);
  });

  it("does not refetch layer images for highlight-only preview churn when the base preview is unchanged", async () => {
    const fetchLayerImages = vi.fn();

    useConverterStore.setState({
      batchMode: false,
      imageFile: makeFile("preview.png"),
      lut_name: "test_lut",
      sessionId: "session-1",
      previewImageUrl: "/api/files/highlight-a.png",
      previewBaseImageUrl: "/api/files/preview-base.png",
      layerImages: [{ layer_index: 0, name: "Layer 1", url: "/api/files/layer-a" }],
      layerImagesLoading: false,
      layerImagesOpen: true,
      fetchLayerImages,
    });
    useConverterStore.setState({
      layerImagesSourceKey: buildLayerImagesSourceKey(useConverterStore.getState()),
    });

    render(<ActionBar />);

    act(() => {
      useConverterStore.setState({
        previewImageUrl: "/api/files/highlight-b.png",
      });
    });

    await act(async () => {
      await Promise.resolve();
    });

    expect(fetchLayerImages).not.toHaveBeenCalled();
  });

  it("renders a warning StatusBanner with one-click rerun preview when errorMeta requests rerun_preview, and clears on dismiss", () => {
    const submitPreview = vi.fn();
    useConverterStore.setState({
      batchMode: false,
      imageFile: makeFile("art.png"),
      lut_name: "test_lut",
      submitPreview,
      error: translations.api_error_preview_expired.zh,
      errorMeta: {
        code: "preview_session_expired",
        statusCode: 409,
        recoverable: true,
        action: "rerun_preview",
        stage: "preview",
        requestId: "req-rerun-1",
      },
    });

    render(<ActionBar />);

    const banner = screen.getByTestId("converter-diagnostic-banner");
    expect(banner).toHaveAttribute("data-tone", "warning");
    expect(banner).toHaveAttribute("role", "status");
    expect(screen.getByText(translations.api_error_preview_expired.zh)).toBeInTheDocument();

    const rerunBtn = screen.getByTestId("converter-diagnostic-rerun");
    fireEvent.click(rerunBtn);
    expect(submitPreview).toHaveBeenCalledOnce();

    fireEvent.click(screen.getByTestId("converter-diagnostic-dismiss"));
    expect(useConverterStore.getState().error).toBeNull();
    expect(useConverterStore.getState().errorMeta).toBeNull();
  });

  it("renders an error alert StatusBanner without rerun button for non-preview errors", () => {
    useConverterStore.setState({
      batchMode: false,
      imageFile: makeFile("art.png"),
      lut_name: "test_lut",
      error: translations.api_error_out_of_memory.zh,
      errorMeta: {
        code: "processing_out_of_memory",
        statusCode: 507,
        recoverable: true,
        action: null,
        stage: "export",
        requestId: "req-oom-1",
      },
    });

    render(<ActionBar />);

    const banner = screen.getByTestId("converter-diagnostic-banner");
    expect(banner).toHaveAttribute("data-tone", "error");
    expect(banner).toHaveAttribute("role", "alert");
    expect(screen.queryByTestId("converter-diagnostic-rerun")).toBeNull();
  });

  it("preserves a 507 error banner when a previous preview session already exists", async () => {
    const fetchLayerImagesSpy = vi
      .spyOn(converterApi, "fetchLayerImages")
      .mockResolvedValue({
        session_id: "existing-session",
        layers: [{ layer_index: 0, name: "Layer 1", url: "/api/files/layer-1" }],
      });

    useConverterStore.setState({
      batchMode: false,
      imageFile: makeFile("art.png"),
      lut_name: "test_lut",
      sessionId: "existing-session",
      previewImageUrl: "/api/files/existing-preview.png",
      previewBaseImageUrl: "/api/files/existing-preview.png",
      layerImages: [],
      isLoading: false,
      error: translations.api_error_out_of_memory.zh,
      errorMeta: {
        code: "processing_out_of_memory",
        statusCode: 507,
        recoverable: true,
        action: null,
        stage: "preview",
        requestId: "req-oom-existing",
      },
      fetchLayerImages: useConverterStore.getInitialState().fetchLayerImages,
    });

    render(<ActionBar />);

    await waitFor(() => {
      expect(fetchLayerImagesSpy).toHaveBeenCalledOnce();
      expect(screen.getByRole("img")).toHaveAttribute("src", "/api/files/layer-1");
    });
    expect(useConverterStore.getState().error).toBe(translations.api_error_out_of_memory.zh);
    expect(screen.getByTestId("converter-diagnostic-banner")).toBeVisible();
  });
});
