/**
 * Property 2: Block_Size and Gap sliders follow mode-specific enable rules.
 *
 * Tag: Feature: calibration-swatch-config, Property 2: Block_Size and Gap sliders follow mode rules
 *
 * **Validates: Requirements 4.1, 4.2, 4.3, 4.4, 5.1**
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, render, screen, cleanup } from "@testing-library/react";
import { calibrationGenerate } from "../api/calibration";
import { useSlicerStore } from "../stores/slicerStore";
import CalibrationPanel from "../components/CalibrationPanel";
import { useCalibrationStore } from "../stores/calibrationStore";
import { CalibrationColorMode } from "../api/types";

vi.mock("../api/calibration", () => ({
  calibrationGenerate: vi.fn(),
  generateSingleStageKit: vi.fn(),
}));

beforeEach(() => {
  useCalibrationStore.setState({
    workflow: "legacy",
    color_mode: CalibrationColorMode.FOUR_COLOR_CMYW,
    block_size: 5,
    gap: 0.84,
    backing_thickness: 1.2,
    eight_color_full_export: false,
    singleStageLayerHeightMm: 0.08,
    isLoading: false,
    error: null,
    downloadUrl: null,
    previewImageUrl: null,
    modelUrl: null,
    statusMessage: null,
  });
});

afterEach(() => {
  cleanup();
});

describe("Feature: calibration-swatch-config, Property 2: Block_Size, Gap, and Backing Thickness sliders follow mode rules", () => {
  it.each(Object.values(CalibrationColorMode))(
    "keeps every slider enabled in %s",
    (mode) => {
      useCalibrationStore.setState({ color_mode: mode });

      render(<CalibrationPanel />);

      const sliders = screen.getAllByRole("slider");
      expect(sliders.length).toBeGreaterThanOrEqual(3);
      sliders.forEach((slider) => expect(slider).not.toBeDisabled());
    },
  );
});

it.each([CalibrationColorMode.EIGHT_COLOR, CalibrationColorMode.FIVE_COLOR_EXT])(
  "requires generation again after switching from %s to RYBW",
  async (mode) => {
    const previous = useSlicerStore.getState();
    useSlicerStore.setState({
      slicers: [{ id: "bambu_studio", display_name: "Bambu Studio" }],
      selectedSlicerId: "bambu_studio",
      detectSlicers: vi.fn(),
      isDetecting: false,
    });
    try {
      useCalibrationStore.getState().setColorMode(mode);
      vi.mocked(calibrationGenerate).mockResolvedValueOnce({
        status: "ok", message: "kit", download_url: "/api/files/kit.zip",
        preview_url: null, layer_urls: null, warnings: [],
      });
      await useCalibrationStore.getState().submitLegacyGenerate();
      render(<CalibrationPanel />);
      expect(screen.getByRole("link", { name: "下载校准文件" })).toHaveAttribute("href", "/api/files/kit.zip");
      fireEvent.click(screen.getByRole("combobox"));
      fireEvent.click(await screen.findByRole("option", { name: CalibrationColorMode.FOUR_COLOR_RYBW }));
      expect(useCalibrationStore.getState().downloadUrl).toBeNull();
      expect(screen.getByRole("button", { name: "生成并在 Bambu Studio 中打开" })).toBeEnabled();
    } finally {
      useSlicerStore.setState(previous);
    }
  },
);
