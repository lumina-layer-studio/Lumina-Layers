import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import CalibrationPanel from "../components/CalibrationPanel";
import ExtractorPanel from "../components/ExtractorPanel";
import { LUT_MATERIAL_PROFILE_GUIDE_DISMISSED_KEY } from "../components/ui/LutMaterialProfileGuide";
import { useSettingsStore } from "../stores/settingsStore";
import { useWidgetStore } from "../stores/widgetStore";

vi.mock("../api/calibration", () => ({
  calibrationGenerate: vi.fn(),
  generateSingleStageKit: vi.fn(),
}));

vi.mock("../api/extractor", () => ({
  colorcheckerConfirm: vi.fn(),
  colorcheckerRelease: vi.fn(),
  colorcheckerTouch: vi.fn(() => Promise.resolve()),
  extractColors: vi.fn(),
  listGradientCardMaterials: vi.fn(() => Promise.resolve({ materials: [] })),
  manualFixCell: vi.fn(),
}));

vi.mock("../components/sections/SlicerSelector", () => ({
  default: () => <div data-testid="calibration-slicer-selector" />,
}));

describe("LutMaterialProfileGuide in CalibrationPanel and ExtractorPanel", () => {
  beforeEach(() => {
    localStorage.removeItem(LUT_MATERIAL_PROFILE_GUIDE_DISMISSED_KEY);
    localStorage.removeItem("lumina.material-archive-guide.dismissed.v1");
    useSettingsStore.setState({ language: "zh" });
    useWidgetStore.setState({ activeTab: "calibration" });
  });

  it("renders the full guide and both actions in CalibrationPanel and navigates on click", () => {
    const setActiveTabSpy = vi.spyOn(useWidgetStore.getState(), "setActiveTab");
    render(<CalibrationPanel />);

    const guide = screen.getByTestId("lut-material-profile-guide");
    expect(guide).toBeInTheDocument();
    expect(guide).toHaveAttribute("data-compact", "false");
    expect(screen.getByText("推荐优先使用耗材档案")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "去耗材库找现成档案" }));
    expect(setActiveTabSpy).toHaveBeenCalledWith("material-library");

    fireEvent.click(screen.getByRole("button", { name: "去打印单卷梯度卡" }));
    expect(setActiveTabSpy).toHaveBeenCalledWith("gradient-card-generate");
    setActiveTabSpy.mockRestore();
  });

  it("renders the compact guide and both actions in ExtractorPanel and navigates on click", () => {
    const setActiveTabSpy = vi.spyOn(useWidgetStore.getState(), "setActiveTab");
    render(<ExtractorPanel />);

    const guide = screen.getByTestId("lut-material-profile-guide");
    expect(guide).toBeInTheDocument();
    expect(guide).toHaveAttribute("data-compact", "true");

    fireEvent.click(screen.getByRole("button", { name: "去耗材库找现成档案" }));
    expect(setActiveTabSpy).toHaveBeenCalledWith("material-library");

    fireEvent.click(screen.getByRole("button", { name: "去打印单卷梯度卡" }));
    expect(setActiveTabSpy).toHaveBeenCalledWith("gradient-card-generate");
    setActiveTabSpy.mockRestore();
  });

  it("dismisses immediately, persists across both panels, and does not touch MaterialArchiveGuide key", () => {
    const cal = render(<CalibrationPanel />);
    fireEvent.click(screen.getByRole("button", { name: "不再提示" }));
    expect(screen.queryByTestId("lut-material-profile-guide")).not.toBeInTheDocument();
    expect(localStorage.getItem(LUT_MATERIAL_PROFILE_GUIDE_DISMISSED_KEY)).toBe("true");
    expect(localStorage.getItem("lumina.material-archive-guide.dismissed.v1")).toBeNull();
    cal.unmount();

    const calRevisit = render(<CalibrationPanel />);
    expect(screen.queryByTestId("lut-material-profile-guide")).not.toBeInTheDocument();
    calRevisit.unmount();

    const extRevisit = render(<ExtractorPanel />);
    expect(screen.queryByTestId("lut-material-profile-guide")).not.toBeInTheDocument();
    extRevisit.unmount();
  });
});
