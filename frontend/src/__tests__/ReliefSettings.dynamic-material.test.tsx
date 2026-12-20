import { beforeEach, describe, expect, it } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";

import { ModelingMode } from "../api/types";
import { converterDocumentHistory } from "../stores/converter/store";
import ReliefSettings from "../components/sections/ReliefSettings";
import { DEFAULT_STATE, useConverterStore } from "../stores/converter";
import { effectiveBackingThicknessMm } from "../utils/printLayers";

describe("ReliefSettings dynamic material depth", () => {
  beforeEach(() => {
    useConverterStore.setState({
      ...DEFAULT_STATE,
      source_version: "material",
      modeling_mode: ModelingMode.HIGH_FIDELITY,
      enable_relief: true,
      spacer_thick: 0.2,
      heightmap_max_height: 1,
      materialLayerCount: 5,
      materialDynamicLayerCountEnabled: false,
      materialMaxLayerCount: 9,
    } as never);
  });

  it("records one reversible history entry when the brightness rule changes", async () => {
    const palette = [{ matched_hex: "ffffff", quantized_hex: "ffffff", pixel_count: 1, percentage: 100 }];
    useConverterStore.setState({ autoHeightMode: "darker-higher", palette,
      color_height_map: { ffffff: 0.8 }, manualColorHeights: { ffffff: 0.8 } });
    converterDocumentHistory.reset();
    render(<ReliefSettings />);
    fireEvent.click(screen.getByRole("combobox"));
    fireEvent.click(screen.getByRole("option", { name: "浅色凸起" }));
    expect(useConverterStore.getState().autoHeightMode).toBe("lighter-higher");
    expect(useConverterStore.getState().manualColorHeights).toEqual({});
    await act(async () => { await converterDocumentHistory.undo(); });
    expect(useConverterStore.getState()).toMatchObject({ autoHeightMode: "darker-higher",
      manualColorHeights: { ffffff: 0.8 }, color_height_map: { ffffff: 0.8 } });
    expect(converterDocumentHistory.store.getState().canUndo).toBe(false);
  });

  it.each([0.04, 0.08])("uses the longest surviving recipe in the slider minimum at %s mm", step => {
    useConverterStore.setState({ materialLayerCount: 8, materialLayerHeightMm: step });
    useConverterStore.getState().upsertRecipeOverrides(["patch"], Array(10).fill(1), "Top2Bottom");
    render(<ReliefSettings />);
    expect(Number(screen.getByRole("slider", { name: "最大高度" }).getAttribute("min")))
      .toBeCloseTo(11 * step - effectiveBackingThicknessMm(0.2, step));
  });

  it("keeps the fixed layer count as the relief minimum when dynamic mode is off", () => {
    render(<ReliefSettings />);

    const slider = screen.getByRole("slider", { name: "最大高度" });
    expect(Number(slider.getAttribute("min"))).toBeCloseTo(0.24, 10);
  });

  it("uses the configured dynamic maximum as the relief minimum", () => {
    useConverterStore.setState({
      materialDynamicLayerCountEnabled: true,
      materialMaxLayerCount: 9,
    } as never);

    render(<ReliefSettings />);

    const slider = screen.getByRole("slider", { name: "最大高度" });
    expect(Number(slider.getAttribute("min"))).toBeCloseTo(0.56, 10);
  });
});
