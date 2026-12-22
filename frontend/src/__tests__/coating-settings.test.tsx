import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import CoatingSettings from "../components/sections/CoatingSettings";
import {
  COATING_HEIGHT_STEP_MM,
  MAX_COATING_HEIGHT_MM,
  MIN_COATING_HEIGHT_MM,
  normalizeCoatingHeightMm,
} from "../constants/coating";
import { buildFullRecipe, exportConverterRecipe } from "../recipe/exportRecipe";
import { restoreConverterRecipe } from "../recipe/importRecipe";
import { listGradientCardMaterials } from "../api/extractor";
import { captureConversionParameters, normalizeConversionPreferences } from "../stores/conversionPreferences";
import { useConverterStore } from "../stores/converter";
import { DEFAULT_STATE } from "../stores/converter/store";
import { I18nProvider } from "../i18n/context";
import { translations } from "../i18n/translations";
import { DEFAULT_SETTINGS, useSettingsStore } from "../stores/settingsStore";
import { buildBatchParams, buildGenerateParams } from "../stores/converter/requests";
import { buildConversionSourceParams } from "../stores/converter/sources";

vi.mock("../api/extractor", () => ({ listGradientCardMaterials: vi.fn() }));
vi.unmock("../i18n/context");

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(listGradientCardMaterials).mockResolvedValue({ status: "ok", message: "ok", materials: [] });
  useConverterStore.setState({ ...DEFAULT_STATE, enable_coating: false });
});

describe("coating toggle and thickness", () => {
  it("enables coating without a material selector or library request", () => {
    render(<CoatingSettings />);
    expect(screen.queryByRole("slider")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("switch", { name: /coating_enable/ }));
    expect(useConverterStore.getState().enable_coating).toBe(true);
    expect(screen.getByRole("slider")).toBeInTheDocument();
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
    expect(listGradientCardMaterials).not.toHaveBeenCalled();
  });

  it("keeps the selected thickness when coating is toggled off and on", () => {
    useConverterStore.setState({ enable_coating: true });
    render(<CoatingSettings />);
    fireEvent.change(screen.getByRole("slider"), { target: { value: "0.12" } });
    expect(useConverterStore.getState().coating_height_mm).toBe(0.12);
    fireEvent.click(screen.getByRole("switch", { name: /coating_enable/ }));
    expect(screen.queryByRole("slider")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("switch", { name: /coating_enable/ }));
    expect(screen.getByRole("slider")).toHaveValue("0.12");
  });

  it.each(["zh", "en"] as const)("keeps coating available in model texture mode (%s)", (language) => {
    useSettingsStore.setState({ language });
    useConverterStore.setState({ enable_coating: true, coating_height_mm: 0.12, lut_name: "colors" });
    render(<I18nProvider><CoatingSettings /></I18nProvider>);
    const toggle = screen.getByRole("switch", { name: translations.coating_enable[language] });
    expect(toggle).toBeChecked();
    act(() => useConverterStore.getState().setModelSurfaceEnabled(true));
    expect(toggle).toBeEnabled();
    expect(toggle).toBeChecked();
    expect(screen.getByRole("slider")).toHaveValue("0.12");
    const hint = translations.coating_model_surface_embed_hint[language];
    expect(hint).toMatch(language === "zh" ? /透明镀层.*齐平嵌入/ : /transparent coating.*flush/i);
    expect(hint).not.toMatch(language === "zh" ? /我们/ : /\bwe\b/i);
    expect(screen.getByText(hint)).toBeVisible();
    const state = useConverterStore.getState();
    const source = buildConversionSourceParams(state)!;
    const params = buildGenerateParams(state, DEFAULT_SETTINGS, source, undefined, undefined);
    expect(params.enable_coating).toBe(true);
    expect(params.coating_height_mm).toBe(0.12);
    act(() => useConverterStore.getState().setEnableCoating(false));
    expect(screen.queryByText(hint)).not.toBeInTheDocument();
    act(() => useConverterStore.getState().setModelSurfaceEnabled(false));
    expect(toggle).toBeEnabled();
    expect(toggle).not.toBeChecked();
  });

  it("sends only the coating switch and thickness for single and batch generation", () => {
    const state = { ...useConverterStore.getState(), lut_name: "colors", enable_coating: true, coating_height_mm: 0.12 };
    const source = buildConversionSourceParams(state)!;
    for (const params of [
      buildGenerateParams(state, DEFAULT_SETTINGS, source, undefined, undefined),
      buildBatchParams(state, DEFAULT_SETTINGS, source),
    ]) {
      expect(params.enable_coating).toBe(true);
      expect(params.coating_height_mm).toBe(0.12);
      expect(params).not.toHaveProperty("coating_material");
    }
  });

  it("supports 0.16 and 0.20 mm slider bounds and clamps values above 0.20 mm", () => {
    useConverterStore.setState({ enable_coating: true });
    render(<CoatingSettings />);
    const slider = screen.getByRole("slider");
    expect(slider).toHaveAttribute("min", String(MIN_COATING_HEIGHT_MM));
    expect(slider).toHaveAttribute("max", String(MAX_COATING_HEIGHT_MM));
    expect(slider).toHaveAttribute("step", String(COATING_HEIGHT_STEP_MM));

    fireEvent.change(slider, { target: { value: "0.16" } });
    expect(useConverterStore.getState().coating_height_mm).toBe(0.16);

    fireEvent.change(slider, { target: { value: "0.2" } });
    expect(useConverterStore.getState().coating_height_mm).toBe(0.2);

    act(() => {
      useConverterStore.getState().setCoatingHeightMm(0.3);
    });
    expect(useConverterStore.getState().coating_height_mm).toBe(MAX_COATING_HEIGHT_MM);

    act(() => {
      useConverterStore.getState().setCoatingHeightMm(0.01);
    });
    expect(useConverterStore.getState().coating_height_mm).toBe(MIN_COATING_HEIGHT_MM);
  });

  it("accepts 0.16 and 0.20 mm in conversion preferences and rejects values above 0.20 mm", () => {
    const base = captureConversionParameters({
      ...DEFAULT_STATE,
      enable_coating: true,
      coating_height_mm: 0.16,
    });
    expect(normalizeConversionPreferences({ last: base, presets: [], selectedPresetId: null }).last?.coating_height_mm).toBe(0.16);
    expect(
      normalizeConversionPreferences({
        last: { ...base, coating_height_mm: 0.2 },
        presets: [],
        selectedPresetId: null,
      }).last?.coating_height_mm,
    ).toBe(0.2);
    expect(
      normalizeConversionPreferences({
        last: { ...base, coating_height_mm: 0.22 },
        presets: [],
        selectedPresetId: null,
      }).last,
    ).toBeNull();
  });

  it("normalizes typed 0.19 mm input, store setter, requests, preferences, and recipes to 0.20 mm", async () => {
    useConverterStore.setState({ enable_coating: true, coating_height_mm: 0.08 });
    render(<CoatingSettings />);

    const input = screen.getByRole("textbox");
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: "0.19" } });
    fireEvent.blur(input);

    expect(useConverterStore.getState().coating_height_mm).toBe(0.2);
    expect(input).toHaveValue("0.20");

    act(() => {
      useConverterStore.getState().setCoatingHeightMm(0.15);
    });
    expect(useConverterStore.getState().coating_height_mm).toBe(0.16);
    expect(normalizeCoatingHeightMm(0.17)).toBe(0.18);

    const unquantizedState = {
      ...useConverterStore.getState(),
      lut_name: "colors",
      enable_coating: true,
      coating_height_mm: 0.19,
    };
    const source = buildConversionSourceParams(unquantizedState)!;
    expect(buildGenerateParams(unquantizedState, DEFAULT_SETTINGS, source, undefined, undefined).coating_height_mm).toBe(0.2);
    expect(buildBatchParams(unquantizedState, DEFAULT_SETTINGS, source).coating_height_mm).toBe(0.2);

    const base = captureConversionParameters(unquantizedState);
    expect(base.coating_height_mm).toBe(0.2);
    expect(
      normalizeConversionPreferences({
        last: { ...base, coating_height_mm: 0.19 },
        presets: [],
        selectedPresetId: null,
      }).last?.coating_height_mm,
    ).toBe(0.2);

    const exported = exportConverterRecipe(unquantizedState, DEFAULT_SETTINGS);
    expect(exported.coating.coating_height_mm).toBe(0.2);
    const fullRecipe = await buildFullRecipe(
      { ...exported, coating: { enable_coating: true, coating_height_mm: 0.19 } },
      { width: 2, height: 2, mime_type: "image/png" },
      { primary: { filename: "a.png", mime_type: "image/png", byte_size: 1, encoding: "base64", payload_b64: "YQ==" } },
    );
    const restored = restoreConverterRecipe(fullRecipe, []).state;
    expect(restored.coating_height_mm).toBe(0.2);
  });

  it("matches 0.02 mm half-up quantization across all 161 inputs from 0.040 to 0.200 mm in the real text box", () => {
    useConverterStore.setState({ enable_coating: true, coating_height_mm: 0.08 });
    render(<CoatingSettings />);
    const input = screen.getByRole("textbox");

    for (let milli = 40; milli <= 200; milli += 1) {
      const raw = milli / 1000;
      const expected = Math.round(Math.floor(raw / 0.02 + 0.5) * 0.02 * 1_000_000) / 1_000_000;
      // Seed an opposite value so Slider.commitValue always commits the typed value.
      const seed = expected === 0.04 ? 0.2 : 0.04;
      act(() => {
        useConverterStore.setState({ coating_height_mm: seed });
      });

      fireEvent.focus(input);
      fireEvent.change(input, { target: { value: raw.toFixed(3) } });
      fireEvent.blur(input);

      expect(useConverterStore.getState().coating_height_mm).toBe(expected);
      expect(input).toHaveValue(expected.toFixed(2));
      expect(normalizeCoatingHeightMm(raw)).toBe(expected);

      const rawState = {
        ...useConverterStore.getState(),
        lut_name: "colors",
        enable_coating: true,
        coating_height_mm: raw,
      };
      const source = buildConversionSourceParams(rawState)!;
      expect(buildGenerateParams(rawState, DEFAULT_SETTINGS, source, undefined, undefined).coating_height_mm).toBe(expected);
      expect(buildBatchParams(rawState, DEFAULT_SETTINGS, source).coating_height_mm).toBe(expected);
      expect(captureConversionParameters(rawState).coating_height_mm).toBe(expected);
      expect(exportConverterRecipe(rawState, DEFAULT_SETTINGS).coating.coating_height_mm).toBe(expected);
    }

    // Explicit regression assertions for the previously double-rounded boundary cases.
    for (const [typed, expected, display] of [
      ["0.189", 0.18, "0.18"],
      ["0.190", 0.2, "0.20"],
      ["0.149", 0.14, "0.14"],
      ["0.150", 0.16, "0.16"],
    ] as const) {
      act(() => {
        useConverterStore.setState({ coating_height_mm: 0.04 });
      });
      fireEvent.focus(input);
      fireEvent.change(input, { target: { value: typed } });
      fireEvent.blur(input);
      expect(useConverterStore.getState().coating_height_mm).toBe(expected);
      expect(input).toHaveValue(display);
    }
  });
});
