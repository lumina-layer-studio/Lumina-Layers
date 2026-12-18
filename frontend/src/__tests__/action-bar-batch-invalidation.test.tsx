import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { translations } from "../i18n/translations";

// Real ActionBar, SlicerSelector, and stores; only network boundaries and
// heavy unrelated child widgets are mocked.
const mocks = vi.hoisted(() => ({
  convertPreview: vi.fn(),
  convertGenerate: vi.fn(),
  convertBatch: vi.fn(),
  fetchExportMaterialSelection: vi.fn(),
  fetchLayerImages: vi.fn(),
  assertResourceDownloadAvailable: vi.fn(),
  detectSlicers: vi.fn(),
  launchSlicer: vi.fn(),
}));

vi.mock("../api/converter", async () => {
  const actual = await vi.importActual<typeof import("../api/converter")>("../api/converter");
  return {
    ...actual,
    convertPreview: mocks.convertPreview,
    convertGenerate: mocks.convertGenerate,
    convertBatch: mocks.convertBatch,
    fetchExportMaterialSelection: mocks.fetchExportMaterialSelection,
    fetchLayerImages: mocks.fetchLayerImages,
    getGlbStatus: async (sessionId: string) => ({
      session_id: sessionId,
      status: "ready",
      glb_url: `/api/files/${sessionId}.glb`,
      job_token: null,
      error: null,
    }),
  };
});

vi.mock("../api/client", async () => {
  const actual = await vi.importActual<typeof import("../api/client")>("../api/client");
  return {
    ...actual,
    assertResourceDownloadAvailable: mocks.assertResourceDownloadAvailable,
  };
});

vi.mock("../api/slicer", async () => {
  const actual = await vi.importActual<typeof import("../api/slicer")>("../api/slicer");
  return {
    ...actual,
    detectSlicers: mocks.detectSlicers,
    launchSlicer: mocks.launchSlicer,
  };
});

vi.mock("../components/sections/BedSizeSelector", () => ({ default: () => null }));
vi.mock("../components/ui/CanvasPreviewSurface", () => ({ default: () => null }));

import ActionBar from "../components/sections/ActionBar";
import { useConverterStore } from "../stores/converter";
import { useSlicerStore } from "../stores/slicerStore";
import { useSettingsStore } from "../stores/settingsStore";

const BAMBU = { id: "bambu_studio", display_name: "Bambu Studio" };
const COATING_WARNING = {
  code: "coating_stepped_roof_alignment_conflict:target=0.14;deviation=+0.02;recommended=0.12,0.16",
  message: "stepped roof coating alignment conflict",
};

function makeFile(name: string): File {
  return new File(["png"], name, { type: "image/png" });
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.detectSlicers.mockResolvedValue({ slicers: [BAMBU] });
  mocks.fetchExportMaterialSelection.mockResolvedValue({
    ready: true,
    slicer: "BambuStudio",
    printer_id: "bambu-p1s",
    nozzle_size: "0.4",
    device_profile_id: null,
    build_plate_id: null,
    materials: [],
    build_plates: [],
    issues: [],
  });
  mocks.assertResourceDownloadAvailable.mockResolvedValue(undefined);
  mocks.fetchLayerImages.mockResolvedValue({
    session_id: "fresh-single-session",
    layers: [],
  });
  mocks.launchSlicer.mockResolvedValue({ status: "ok", message: "launched" });
  mocks.convertPreview.mockResolvedValue({
    status: "ok",
    message: "preview ok",
    session_id: "fresh-single-session",
    preview_url: "/api/files/fresh-single-preview.png",
    original_url: "/api/files/fresh-single-orig.png",
    palette: [],
    warnings: [],
  });
  mocks.convertGenerate.mockResolvedValue({
    status: "ok",
    message: "single ok",
    download_url: "/api/files/fresh-single.3mf",
    warnings: [],
  });

  useSlicerStore.setState({
    slicers: [BAMBU],
    selectedSlicerId: BAMBU.id,
    isDetecting: false,
    isLaunching: false,
    error: null,
  });
  useSettingsStore.setState({
    slicerSoftware: "bambu_studio",
    lastSlicerId: BAMBU.id,
    customSlicerPath: "",
    enableCompletionNotifications: false,
  } as never);
  useConverterStore.setState({
    projectSettings: null,
    imageFile: null,
    imagePreviewUrl: null,
    batchMode: true,
    batchFiles: [makeFile("a.png"), makeFile("b.png"), makeFile("c.png")],
    batchLoading: false,
    batchResult: null,
    batchPreviewItems: [],
    source_version: "legacy",
    lut_name: "test_lut",
    enable_coating: true,
    coating_height_mm: 0.14,
    enable_relief: false,
    enable_cloisonne: false,
    puzzleEnabled: false,
    largeFormatEnabled: false,
    modelSurfaceEnabled: false,
    isLoading: false,
    isGenerating: false,
    replacePreviewLoading: false,
    contentCommitStatus: "committed",
    error: null,
    sessionId: null,
    modelUrl: null,
    previewGlbUrl: null,
    previewImageUrl: null,
    previewBaseImageUrl: null,
    threemfDiskPath: null,
    downloadUrl: null,
    downloadFormat: null,
    generateWarnings: [],
  } as never);
});

describe("ActionBar batch member changes invalidate stale 3MF output and warnings", () => {
  it("removing a batch member without changing coating thickness invalidates old batch 3MF and triggers fresh batch generation on export click", async () => {
    mocks.convertBatch
      .mockResolvedValueOnce({
        status: "ok",
        message: "old batch ok",
        download_url: "/api/files/old-batch-3.3mf",
        preview_3d_url: "/api/files/old-batch-3.glb",
        preview_items: [{ filename: "a.png", glb_url: "/api/files/a.glb", position_mm: [0, 0] }],
        results: [
          { filename: "a.png", status: "success" },
          { filename: "b.png", status: "success" },
          { filename: "c.png", status: "success" },
        ],
        warnings: [COATING_WARNING],
      })
      .mockResolvedValueOnce({
        status: "ok",
        message: "new batch ok",
        download_url: "/api/files/new-batch-2.3mf",
        preview_3d_url: "/api/files/new-batch-2.glb",
        preview_items: [{ filename: "a.png", glb_url: "/api/files/a2.glb", position_mm: [0, 0] }],
        results: [
          { filename: "a.png", status: "success" },
          { filename: "b.png", status: "success" },
        ],
        warnings: [],
      });

    render(<ActionBar />);

    await act(async () => {
      await useConverterStore.getState().submitBatch();
    });

    expect(
      screen.getByText(translations.coating_stepped_roof_alignment_warning_title.zh),
    ).toBeInTheDocument();
    expect(useConverterStore.getState().downloadUrl).toBe("/api/files/old-batch-3.3mf");
    expect(useConverterStore.getState().downloadFormat).toBe("3mf");

    // Remove 1 member without touching coating thickness.
    act(() => {
      useConverterStore.getState().removeBatchFile(2);
    });

    expect(
      screen.queryByText(translations.coating_stepped_roof_alignment_warning_title.zh),
    ).not.toBeInTheDocument();
    const afterRemove = useConverterStore.getState();
    expect(afterRemove.batchMode).toBe(true);
    expect(afterRemove.batchFiles).toHaveLength(2);
    expect(afterRemove.batchResult).toBeNull();
    expect(afterRemove.downloadUrl).toBeNull();
    expect(afterRemove.downloadFormat).toBeNull();
    expect(afterRemove.threemfDiskPath).toBeNull();
    expect(afterRemove.modelUrl).toBeNull();
    expect(afterRemove.previewGlbUrl).toBeNull();
    expect(afterRemove.batchPreviewItems).toEqual([]);
    expect(afterRemove.generateWarnings).toEqual([]);

    // Clicking the main output button must NOT open old-batch-3.3mf; it must generate fresh 2-image batch.
    const launchBtn = screen.getByRole("button", { name: new RegExp(BAMBU.display_name) });
    await act(async () => {
      fireEvent.click(launchBtn);
    });

    await waitFor(() => {
      expect(mocks.convertBatch).toHaveBeenCalledTimes(2);
      expect(mocks.launchSlicer).toHaveBeenCalledTimes(1);
    });
    expect(mocks.convertBatch.mock.calls[1]?.[0]).toHaveLength(2);
    expect(mocks.launchSlicer).toHaveBeenCalledWith(
      expect.objectContaining({
        download_url: "/api/files/new-batch-2.3mf",
      }),
    );
    expect(mocks.launchSlicer).not.toHaveBeenCalledWith(
      expect.objectContaining({
        download_url: "/api/files/old-batch-3.3mf",
      }),
    );
  });

  it("downgrading from 2-image batch to single image without changing coating thickness invalidates old batch 3MF and does not open it on export click", async () => {
    useConverterStore.setState({
      batchMode: true,
      batchFiles: [makeFile("a.png"), makeFile("b.png")],
    } as never);

    mocks.convertBatch.mockResolvedValueOnce({
      status: "ok",
      message: "old batch ok",
      download_url: "/api/files/old-batch-2.3mf",
      preview_3d_url: "/api/files/old-batch-2.glb",
      preview_items: [{ filename: "a.png", glb_url: "/api/files/a.glb", position_mm: [0, 0] }],
      results: [
        { filename: "a.png", status: "success" },
        { filename: "b.png", status: "success" },
      ],
      warnings: [COATING_WARNING],
    });

    render(<ActionBar />);

    await act(async () => {
      await useConverterStore.getState().submitBatch();
    });

    expect(
      screen.getByText(translations.coating_stepped_roof_alignment_warning_title.zh),
    ).toBeInTheDocument();
    expect(useConverterStore.getState().downloadUrl).toBe("/api/files/old-batch-2.3mf");

    // Remove second file -> auto-downgrade to single image without changing coating thickness.
    act(() => {
      useConverterStore.getState().removeBatchFile(1);
    });

    expect(
      screen.queryByText(translations.coating_stepped_roof_alignment_warning_title.zh),
    ).not.toBeInTheDocument();
    const afterDowngrade = useConverterStore.getState();
    expect(afterDowngrade.batchMode).toBe(false);
    expect(afterDowngrade.imageFile?.name).toBe("a.png");
    expect(afterDowngrade.batchResult).toBeNull();
    expect(afterDowngrade.downloadUrl).toBeNull();
    expect(afterDowngrade.downloadFormat).toBeNull();
    expect(afterDowngrade.threemfDiskPath).toBeNull();
    expect(afterDowngrade.modelUrl).toBeNull();
    expect(afterDowngrade.previewGlbUrl).toBeNull();
    expect(afterDowngrade.batchPreviewItems).toEqual([]);
    expect(afterDowngrade.generateWarnings).toEqual([]);

    // Clicking the main output button must run the single-image pipeline instead of opening old-batch-2.3mf.
    const launchBtn = screen.getByRole("button", { name: new RegExp(BAMBU.display_name) });
    await act(async () => {
      fireEvent.click(launchBtn);
    });

    await waitFor(() => {
      expect(mocks.convertPreview).toHaveBeenCalledTimes(1);
      expect(mocks.convertGenerate).toHaveBeenCalledTimes(1);
      expect(mocks.launchSlicer).toHaveBeenCalledTimes(1);
    });
    expect(mocks.launchSlicer).toHaveBeenCalledWith(
      expect.objectContaining({
        download_url: "/api/files/fresh-single.3mf",
      }),
    );
    expect(mocks.launchSlicer).not.toHaveBeenCalledWith(
      expect.objectContaining({
        download_url: "/api/files/old-batch-2.3mf",
      }),
    );
  });

  it("appending or clearing batch files invalidates downloadUrl, downloadFormat, previews, and warnings", () => {
    useConverterStore.setState({
      batchMode: true,
      batchFiles: [makeFile("a.png"), makeFile("b.png")],
      batchResult: {
        status: "ok",
        message: "ok",
        download_url: "/api/files/old.3mf",
        results: [],
        warnings: [COATING_WARNING],
      } as never,
      downloadUrl: "/api/files/old.3mf",
      downloadFormat: "3mf",
      threemfDiskPath: "/tmp/old.3mf",
      modelUrl: "/api/files/old.glb",
      previewGlbUrl: "/api/files/old.glb",
      batchPreviewItems: [{ filename: "a.png", glb_url: "/api/files/a.glb", position_mm: [0, 0] }] as never,
      generateWarnings: [COATING_WARNING.code],
    } as never);

    act(() => {
      useConverterStore.getState().handleFilesSelect([makeFile("c.png")]);
    });
    expect(useConverterStore.getState()).toMatchObject({
      batchMode: true,
      batchResult: null,
      downloadUrl: null,
      downloadFormat: null,
      threemfDiskPath: null,
      modelUrl: null,
      previewGlbUrl: null,
      batchPreviewItems: [],
      generateWarnings: [],
    });

    useConverterStore.setState({
      downloadUrl: "/api/files/old2.3mf",
      downloadFormat: "3mf",
      batchResult: { status: "ok", message: "ok", results: [], warnings: [COATING_WARNING] } as never,
      previewGlbUrl: "/api/files/old2.glb",
      generateWarnings: [COATING_WARNING.code],
    } as never);

    act(() => {
      useConverterStore.getState().addBatchFiles([makeFile("d.png")]);
    });
    expect(useConverterStore.getState()).toMatchObject({
      batchResult: null,
      downloadUrl: null,
      downloadFormat: null,
      previewGlbUrl: null,
      generateWarnings: [],
    });

    useConverterStore.setState({
      downloadUrl: "/api/files/old3.3mf",
      downloadFormat: "3mf",
      batchResult: { status: "ok", message: "ok", results: [], warnings: [COATING_WARNING] } as never,
      previewGlbUrl: "/api/files/old3.glb",
      generateWarnings: [COATING_WARNING.code],
    } as never);

    act(() => {
      useConverterStore.getState().clearBatchFiles();
    });
    expect(useConverterStore.getState()).toMatchObject({
      batchFiles: [],
      batchResult: null,
      downloadUrl: null,
      downloadFormat: null,
      previewGlbUrl: null,
      generateWarnings: [],
    });
  });
});
