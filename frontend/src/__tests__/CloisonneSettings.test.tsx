import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import CloisonneSettings from "../components/sections/CloisonneSettings";
import { getCloisonneMinWireWidthMm } from "../utils/cloisonneLimits";
import { I18nProvider } from "../i18n/context";
import { useConverterStore } from "../stores/converter";
import { buildGenerateParams } from "../stores/converter/requests";
import { useSettingsStore } from "../stores/settingsStore";
import { ModelingMode } from "../api/types";

vi.unmock("../i18n/context");

function renderCloisonne() {
  return render(
    <I18nProvider>
      <CloisonneSettings />
    </I18nProvider>,
  );
}

describe("CloisonneSettings R4 UI & store contract", () => {
  beforeEach(() => {
    useSettingsStore.setState({ language: "zh", nozzleSize: "0.4" });
    useConverterStore.setState({
      imageFile: new File(["png"], "photo.png", { type: "image/png" }),
      batchMode: false,
      batchFiles: [],
      modeling_mode: ModelingMode.HIGH_FIDELITY,
      svg_hole_compensation_enabled: false,
      enable_relief: false,
      enable_cloisonne: false,
      cloisonne_wire_auto_match: true,
      cloisonne_wire_source: "structural",
      cloisonne_fill_mode: "printed",
      cloisonne_enamel_mode: "auto",
      cloisonne_wire_profile: "bevel",
      wire_width_mm: 0.4,
      wire_height_mm: 0.4,
    });
  });

  it("reveals R4 controls when enabled on raster images and disables Native SVG option", () => {
    renderCloisonne();

    const toggle = screen.getByRole("switch", { name: /启用掐丝珐琅/ });
    expect(toggle).not.toBeChecked();
    expect(screen.queryByText("金丝来源")).not.toBeInTheDocument();

    fireEvent.click(toggle);

    expect(useConverterStore.getState().enable_cloisonne).toBe(true);
    expect(useConverterStore.getState().cloisonne_wire_source).toBe("structural");
    expect(screen.getByText("金丝来源")).toBeInTheDocument();
    expect(screen.getByText("填釉工艺")).toBeInTheDocument();
    expect(screen.getByText("釉面着色")).toBeInTheDocument();
    expect(screen.getByText("金丝截面")).toBeInTheDocument();

    const svgRadio = screen.getByRole("radio", { name: "原生 SVG" });
    expect(svgRadio).toBeDisabled();
  });

  it.each([
    ["zh", "多色直打", "空槽滴胶", "用单独上传的线稿布丝，釉色取自主图。", "用单独上传的线稿布丝，空槽滴胶仅打印白底板与金色围堰。"],
    ["en", "Printed", "Hollow", "Use a separate drawing for the wire and the artwork for the enamel.", "Use a separate drawing for the wire; Hollow mode prints only the white base and gold walls."],
  ] as const)("describes custom wire maps for the selected fill craft in %s", (language, printed, hollow, printedHint, hollowHint) => {
    useSettingsStore.setState({ language });
    useConverterStore.setState({ enable_cloisonne: true, cloisonne_wire_source: "custom" });
    renderCloisonne();

    expect(screen.getByText(printedHint)).toBeVisible();
    fireEvent.click(screen.getByRole("radio", { name: hollow }));
    expect(screen.getByText(hollowHint)).toBeVisible();
    expect(screen.queryByText(printedHint)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: printed }));
    expect(screen.getByText(printedHint)).toBeVisible();
    expect(screen.queryByText(hollowHint)).not.toBeInTheDocument();
  });

  it("hides enamel shading controls when switching to hollow resin cells", () => {
    useConverterStore.setState({ enable_cloisonne: true });
    renderCloisonne();

    expect(screen.getByText("釉面着色")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: "空槽滴胶" }));

    expect(useConverterStore.getState().cloisonne_fill_mode).toBe("empty");
    expect(screen.queryByText("釉面着色")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("radio", { name: "多色直打" }));
    expect(screen.getByText("釉面着色")).toBeInTheDocument();
  });

  it("allows enabling on SVG inputs in VECTOR mode, auto-selects Native SVG, clears hole compensation, and falls back when switching back to raster", () => {
    useConverterStore.setState({
      imageFile: new File(["<svg/>"], "badge.svg", { type: "image/svg+xml" }),
      modeling_mode: ModelingMode.VECTOR,
      svg_hole_compensation_enabled: true,
    });
    renderCloisonne();

    const toggle = screen.getByRole("switch", { name: /启用掐丝珐琅/ });
    expect(toggle).not.toBeDisabled();

    fireEvent.click(toggle);

    const afterEnable = useConverterStore.getState();
    expect(afterEnable.enable_cloisonne).toBe(true);
    expect(afterEnable.cloisonne_wire_source).toBe("svg");
    expect(afterEnable.svg_hole_compensation_enabled).toBe(false);
    expect(screen.getByRole("radio", { name: "原生 SVG" })).toBeChecked();

    // Replacing with a raster image safely falls back from svg to structural.
    act(() => {
      useConverterStore.setState({
        imageFile: new File(["jpg"], "cat.jpg", { type: "image/jpeg" }),
        modeling_mode: ModelingMode.HIGH_FIDELITY,
      });
    });

    expect(useConverterStore.getState().cloisonne_wire_source).toBe("structural");
  });

  it("shows an actionable nozzle warning when wire width is below printable limit", () => {
    expect(getCloisonneMinWireWidthMm(0.4, "0.4")).toBeNull();
    expect(getCloisonneMinWireWidthMm(0.2, "0.4")).toEqual({
      nozzleMm: 0.4,
      minRequiredMm: 0.22,
    });

    useConverterStore.setState({
      enable_cloisonne: true,
      wire_width_mm: 0.2,
    });
    renderCloisonne();

    expect(screen.getByRole("status")).toHaveTextContent(/0\.4 mm/);
    expect(screen.getByRole("status")).toHaveTextContent(/0\.22 mm/);

    act(() => {
      useConverterStore.getState().setWireWidthMm(0.48);
    });
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("follows the process until a manual edit, and can restore both recommendations", () => {
    useConverterStore.setState({ projectSettings: null, source_version: "legacy", layer_height_mm: .08 });
    useSettingsStore.setState({ slicerSoftware: "BambuStudio" });
    renderCloisonne();
    fireEvent.click(screen.getByRole("switch", { name: /启用掐丝珐琅/ }));
    expect(useConverterStore.getState().wire_width_mm).toBe(.74);
    fireEvent.click(screen.getByRole("radio", { name: "线稿中心" }));
    fireEvent.click(screen.getByRole("radio", { name: "空槽滴胶" }));
    expect(screen.getByText("经典墙 (Classic)")).toBeVisible();
    expect(screen.getByText("mm · 10 层")).toBeVisible();
    act(() => useConverterStore.getState().setWireWidthMm(.40));
    expect(screen.getByText("当前宽度将打印为平顶。", {exact:false})).toBeVisible();
    act(() => useSettingsStore.setState({ nozzleSize: "0.2" }));
    expect(useConverterStore.getState().wire_width_mm).toBe(.40);
    fireEvent.click(screen.getByRole("button", { name: "恢复工艺推荐" }));
    expect(useConverterStore.getState()).toMatchObject({wire_width_mm: .34, wire_height_mm: .80, cloisonne_wire_auto_match: true});
    act(() => useConverterStore.setState({ layer_height_mm: .12 }));
    expect(useConverterStore.getState().wire_height_mm).toBe(.84);
    act(() => useSettingsStore.setState({ nozzleSize: "0.25", slicerSoftware: "OrcaSlicer" }));
    expect(screen.getByText("A 墙 (Arachne)")).toBeVisible();
    expect(useConverterStore.getState().wire_width_mm).toBe(.40);
    act(() => useConverterStore.setState({ wire_width_mm: .58, wire_height_mm: .36 }));
    expect(useConverterStore.getState().cloisonne_wire_auto_match).toBe(false);
    act(() => useConverterStore.getState().setCloisonneWireProfile("flat"));
    expect(useConverterStore.getState()).toMatchObject({ wire_width_mm: .58, wire_height_mm: .36 });
  });

  it("forwards all four R4 cloisonne fields in buildGenerateParams", () => {
    useConverterStore.setState({
      enable_cloisonne: true,
      cloisonne_wire_source: "lineart",
      cloisonne_fill_mode: "empty",
      cloisonne_enamel_mode: "optical",
      cloisonne_wire_profile: "flat",
      wire_width_mm: 0.64,
      wire_height_mm: 0.56,
    });

    const params = buildGenerateParams(
      useConverterStore.getState(),
      useSettingsStore.getState(),
      { source_kind: "legacy_single", lut_name: "demo" },
      undefined,
      undefined,
    );

    expect(params.enable_cloisonne).toBe(true);
    expect(params.cloisonne_wire_source).toBe("lineart");
    expect(params.cloisonne_fill_mode).toBe("empty");
    expect(params.cloisonne_enamel_mode).toBe("optical");
    expect(params.cloisonne_wire_profile).toBe("flat");
    expect(params.wire_width_mm).toBe(0.64);
    expect(params.wire_height_mm).toBe(0.56);
  });
});

it("shows the custom upload, carries inversion into generation, and resets the source in batch mode", () => {
  useConverterStore.setState({ enable_cloisonne: true, batchMode: false, batchFiles: [],
    cloisonne_wire_source: "structural", cloisonne_wire_map_invert: false, modelUrl: "/previous.glb" });
  renderCloisonne();
  fireEvent.click(screen.getByRole("radio", { name: "自定义掐丝图" }));
  expect(screen.getByText("上传掐丝图")).toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("请先上传掐丝图");
  fireEvent.click(screen.getByRole("switch", { name: "黑底白线反色" }));
  const current = useConverterStore.getState();
  expect(current.modelUrl).toBeNull();
  expect(buildGenerateParams(current, useSettingsStore.getState(), { source_kind: "legacy_single", lut_name: "demo" }, undefined, undefined)).toMatchObject({
    cloisonne_wire_source: "custom", cloisonne_wire_map_invert: true,
  });
  act(() => useConverterStore.setState({ batchMode: true }));
  expect(screen.getByRole("radio", { name: "自定义掐丝图" })).toBeDisabled();
  expect(useConverterStore.getState().cloisonne_wire_source).toBe("structural");
});
