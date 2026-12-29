/**
 * Feature: slicer-launch-integration
 * Property-Based Tests for slicer launch integration
 *
 * Uses Vitest + fast-check
 */
import { describe, it, beforeEach, expect } from "vitest";
import * as fc from "fast-check";
import { resolveSelectedSlicerId } from "../stores/slicerStore";
import type { SlicerInfo } from "../api/types";

// ========== Property 3: 参数变更使 threemfDiskPath 失效 ==========

import { DEFAULT_STATE, useConverterStore } from "../stores/converter";
import { ColorMode, ModelingMode, StructureMode } from "../api/types";

/**
 * Feature: slicer-launch-integration, Property 3: 参数变更使 threemfDiskPath 失效
 * **Validates: Requirements 3.1, 3.3**
 *
 * For any 影响生成结果的参数 setter，当 threemfDiskPath 为非 null 值时，
 * 调用该 setter 后 threemfDiskPath 应变为 null。
 */
describe("Property 3: 参数变更使 threemfDiskPath 失效", () => {
  /** Helper: set threemfDiskPath and downloadUrl to non-null before each assertion */
  function seedThreemfPath() {
    useConverterStore.setState({
      threemfDiskPath: "/some/path.3mf",
      downloadUrl: "/api/files/test",
    });
  }

  /** Helper: assert both fields are null after setter call */
  function expectInvalidated() {
    const state = useConverterStore.getState();
    return state.threemfDiskPath === null && state.downloadUrl === null;
  }

  beforeEach(() => {
    // Reset the complete converter state so property tests cannot leak
    // mutually constrained generation parameters into the next test.
    useConverterStore.setState({
      ...DEFAULT_STATE,
      threemfDiskPath: null,
      downloadUrl: null,
      colorRemapMap: {},
      remapHistory: [],
      palette: [],
      aspectRatio: null,
    });
  });

  type ConverterActions = ReturnType<typeof useConverterStore.getState>;
  const svgInput = () =>
    new File(["<svg />"], "property-input.svg", { type: "image/svg+xml" });
  const BOOLEAN_SETTERS = [
    "setEnableCleanup",
    "setEnableRelief",
    "setEnableOutline",
    "setEnableCloisonne",
    "setEnableCoating",
    "setAddLoop",
  ] as const;
  const INVALIDATING_CHANGES: Array<[string, (actions: ConverterActions) => void]> = [
    ["setTargetWidthMm(10)", (a) => a.setTargetWidthMm(10)],
    ["setTargetWidthMm(400)", (a) => a.setTargetWidthMm(400)],
    ["setTargetHeightMm(10)", (a) => a.setTargetHeightMm(10)],
    ["setTargetHeightMm(400)", (a) => a.setTargetHeightMm(400)],
    ["setSpacerThick(0.2)", (a) => a.setSpacerThick(0.2)],
    ["setSpacerThick(3.5)", (a) => a.setSpacerThick(3.5)],
    ["setQuantizeColors(8)", (a) => a.setQuantizeColors(8)],
    ["setQuantizeColors(256)", (a) => a.setQuantizeColors(256)],
    ...Object.values(ColorMode).map(
      (mode): [string, (a: ConverterActions) => void] => [`setColorMode(${mode})`, (a) => a.setColorMode(mode)],
    ),
    ...Object.values(ModelingMode).map((mode): [string, (a: ConverterActions) => void] => [
      `setModelingMode(${mode})`,
      (a) => {
        useConverterStore.setState({ imageFile: svgInput() });
        seedThreemfPath();
        a.setModelingMode(mode);
      },
    ]),
    ...Object.values(StructureMode).map(
      (mode): [string, (a: ConverterActions) => void] => [`setStructureMode(${mode})`, (a) => a.setStructureMode(mode)],
    ),
    ...BOOLEAN_SETTERS.flatMap((setter) =>
      [true, false].map((enabled): [string, (a: ConverterActions) => void] => [
        `${setter}(${enabled})`,
        (a) => a[setter](enabled),
      ]),
    ),
    ["applyColorRemap", (a) => a.applyColorRemap("FF0000", "00FF00")],
    [
      "undoColorRemap",
      (a) => {
        a.applyColorRemap("FF0000", "00FF00");
        seedThreemfPath();
        a.undoColorRemap();
      },
    ],
    [
      "clearAllRemaps",
      (a) => {
        useConverterStore.setState({ colorRemapMap: { FF0000: "00FF00" }, remapHistory: [] });
        seedThreemfPath();
        a.clearAllRemaps();
      },
    ],
  ];

  // Rows that need extra state seed the artifact themselves after preparing it.
  it.each(INVALIDATING_CHANGES)("%s invalidates threemfDiskPath and downloadUrl", (_name, change) => {
    seedThreemfPath();
    change(useConverterStore.getState());
    expect(expectInvalidated()).toBe(true);
  });

  it("rejects vector relief for double-sided output without invalidating the artifact", () => {
    useConverterStore.setState({
      imageFile: new File(["<svg />"], "vector-input.svg", {
        type: "image/svg+xml",
      }),
      color_mode: ColorMode.FOUR_COLOR_RYBW,
      modeling_mode: ModelingMode.VECTOR,
      structure_mode: StructureMode.DOUBLE_SIDED,
      enable_relief: false,
    });
    seedThreemfPath();

    useConverterStore.getState().setEnableRelief(true);

    expect(useConverterStore.getState()).toMatchObject({
      enable_relief: false,
      structure_mode: StructureMode.DOUBLE_SIDED,
      threemfDiskPath: "/some/path.3mf",
      downloadUrl: "/api/files/test",
    });
  });
});


// ========== Property 5: 切片软件偏好恢复与回退 ==========

import { getDetectedSlicerIdForSoftware } from "../utils/settingsOptionIds";

/**
 * Feature: slicer-launch-integration, Property 5: 切片软件偏好恢复与回退
 * **Validates: Requirements 4.1, 4.2, 4.3**
 *
 * For any 已检测切片软件列表、lastSlicerId 和设置里的 slicerSoftware：
 * - 若设置的软件存在于列表中，则 selectedSlicerId 应等于设置的软件
 * - 若设置的软件是已知软件但未检测到，则 selectedSlicerId 应为 null，不跨软件回退
 * - 若设置的软件无法映射到检测 ID，才允许按 lastSlicerId/第一项做兼容回退
 * - 列表为空时为 null
 */
describe("Property 5: 切片软件偏好恢复与回退", () => {
  /** Arbitrary: non-empty slicer id string */
  const slicerIdArb = fc.string({ minLength: 1, maxLength: 30 }).filter((s) => s.trim().length > 0);
  const slicerSoftwareArb = fc.constantFrom(
    "BambuStudio",
    "OrcaSlicer",
    "SnapmakerOrca",
    "ElegooSlicer",
    "AnycubicSlicerNext",
    "PrusaSlicer",
    "Cura",
  );

  const makeSlicerInfo = (id: string): SlicerInfo => ({
    id,
    display_name: id,
  });

  /** Arbitrary: array of slicer objects with unique ids */
  const slicerListArb = fc
    .uniqueArray(slicerIdArb, { minLength: 0, maxLength: 20, comparator: (a, b) => a === b })
    .map((ids) => ids.map(makeSlicerInfo));

  it("when the configured slicer exists in the list, result prefers that slicer", () => {
    fc.assert(
      fc.property(
        slicerSoftwareArb,
        slicerListArb,
        slicerIdArb,
        (slicerSoftware, slicers, lastSlicerId) => {
          const preferredId = getDetectedSlicerIdForSoftware(slicerSoftware);
          if (!preferredId) return true;
          const withConfigured = slicers.some((s) => s.id === preferredId)
            ? slicers
            : [makeSlicerInfo(preferredId), ...slicers];
          const result = resolveSelectedSlicerId(withConfigured, lastSlicerId, slicerSoftware);
          return result === preferredId;
        }
      ),
      { numRuns: 100 }
    );
  });

  const nonDefaultSlicerSoftwareArb = slicerSoftwareArb.filter(
    (software) => getDetectedSlicerIdForSoftware(software) !== "bambu_studio",
  );

  it("when non-default configured slicer is absent, result is null even if lastSlicerId matches", () => {
    fc.assert(
      fc.property(
        slicerListArb.filter((arr) => arr.length > 0),
        nonDefaultSlicerSoftwareArb,
        fc.nat(),
        (slicers, slicerSoftware, indexSeed) => {
          const preferredId = getDetectedSlicerIdForSoftware(slicerSoftware);
          const isInList = !!preferredId && slicers.some((s) => s.id === preferredId);
          const lastSlicerId = slicers[indexSeed % slicers.length].id;
          if (isInList) return true;
          const result = resolveSelectedSlicerId(slicers, lastSlicerId, slicerSoftware);
          return result === null;
        }
      ),
      { numRuns: 100 }
    );
  });

  it("when non-default configured slicer is absent, result is null instead of the first detected slicer", () => {
    fc.assert(
      fc.property(slicerListArb, nonDefaultSlicerSoftwareArb, slicerIdArb, (slicers, slicerSoftware, lastSlicerId) => {
        const preferredId = getDetectedSlicerIdForSoftware(slicerSoftware);
        const hasConfigured = preferredId ? slicers.some((s) => s.id === preferredId) : false;
        if (hasConfigured) {
          return true;
        }
        const result = resolveSelectedSlicerId(slicers, lastSlicerId, slicerSoftware);
        return result === null;
      }),
      { numRuns: 100 }
    );
  });

  it("when default BambuStudio is absent and other slicers exist, result falls back to an installed slicer", () => {
    fc.assert(
      fc.property(
        slicerListArb
          .map((arr) => arr.filter((s) => s.id !== "bambu_studio"))
          .filter((arr) => arr.length > 0),
        fc.option(slicerIdArb, { nil: null }),
        (slicers, lastSlicerId) => {
          const result = resolveSelectedSlicerId(slicers, lastSlicerId, "BambuStudio");
          return result !== null && slicers.some((s) => s.id === result);
        },
      ),
      { numRuns: 100 },
    );
  });

  it("when slicerSoftware is unknown, result falls back to lastSlicerId or first detected slicer", () => {
    fc.assert(
      fc.property(
        slicerListArb,
        fc.option(slicerIdArb, { nil: null }),
        (slicers, lastSlicerId) => {
          const result = resolveSelectedSlicerId(slicers, lastSlicerId, "UnknownSlicer");
          const restored = slicers.find((s) => s.id === lastSlicerId);
          return result === (restored?.id ?? slicers[0]?.id ?? null);
        },
      ),
      { numRuns: 100 },
    );
  });

  it("when slicer list is empty, result is always null regardless of lastSlicerId", () => {
    fc.assert(
      fc.property(
        fc.option(slicerIdArb, { nil: null }),
        slicerSoftwareArb,
        (lastSlicerId, slicerSoftware) => {
          const result = resolveSelectedSlicerId([], lastSlicerId, slicerSoftware);
          return result === null;
        }
      ),
      { numRuns: 100 }
    );
  });

  it("result is always either an id from the list or null (never an invented value)", () => {
    fc.assert(
      fc.property(
        slicerListArb,
        fc.option(slicerIdArb, { nil: null }),
        slicerSoftwareArb,
        (slicers, lastSlicerId, slicerSoftware) => {
          const result = resolveSelectedSlicerId(slicers, lastSlicerId, slicerSoftware);
          if (result === null) {
            const preferredId = getDetectedSlicerIdForSoftware(slicerSoftware);
            return slicers.length === 0 || !!preferredId;
          }
          return slicers.some((s) => s.id === result);
        }
      ),
      { numRuns: 100 }
    );
  });
});


// ========== Property 6: 品牌配色映射完整性 ==========

import {
  SLICER_BRAND_COLORS,
  getSlicerBrandStyle,
  getSlicerLinkHint,
} from "../components/sections/SlicerSelector";

/**
 * Feature: slicer-launch-integration, Property 6: 品牌配色映射完整性
 * **Validates: Requirements 6.1, 6.2**
 *
 * For any known slicer ID, the brand mapping returns complete Tailwind classes.
 * 品牌配色映射应返回包含 bg、hover、text 三个非空 Tailwind CSS 类名的对象。
 */
describe("Property 6: 品牌配色映射完整性", () => {
  const KNOWN_SLICER_IDS = [
    "bambu_studio",
    "orca_slicer",
    "anycubic_slicer_next",
    "flash_studio",
    "qidi_studio",
    "elegoo_slicer",
    "prusa_slicer",
    "cura",
  ] as const;

  it.each(KNOWN_SLICER_IDS)("%s has bg-, hover:bg- and text- brand classes", (slicerId) => {
    const style = getSlicerBrandStyle(slicerId);
    expect(style.bg).toMatch(/^bg-\S+$/);
    expect(style.hover).toMatch(/^hover:bg-\S+$/);
    expect(style.text).toMatch(/^text-\S+$/);
  });

  it("SLICER_BRAND_COLORS contains exactly the known slicer IDs", () => {
    const keys = Object.keys(SLICER_BRAND_COLORS).sort();
    const expected = [...KNOWN_SLICER_IDS].sort();
    expect(keys).toEqual(expected);
  });

  it.each(["", "unknown_slicer", "BAMBU_STUDIO", "bambu studio"])(
    "unknown slicer ID %j falls back to the default gray style",
    (unknownId) => {
      expect(getSlicerBrandStyle(unknownId)).toMatchObject({
        bg: "bg-slate-600",
        hover: "hover:bg-slate-700",
        text: "text-white",
      });
    },
  );

  it("shows a mismatch hint when selected slicer differs from the configured export slicer", () => {
    const hint = getSlicerLinkHint(
      "anycubic_slicer_next",
      "Anycubic Slicer Next",
      true,
      "orca_slicer",
      "OrcaSlicer",
      (key) => ({
        slicer_preferred_mismatch:
          "Current export format targets {expected}, but the action bar is set to {actual}",
        slicer_preferred_missing:
          "Current export format targets {name}, but the matching slicer is not detected on this device",
      }[key] ?? key),
    );

    expect(hint).toBe(
      "Current export format targets Anycubic Slicer Next, but the action bar is set to OrcaSlicer",
    );
  });

  it("shows a missing hint when the configured slicer is not detected", () => {
    const hint = getSlicerLinkHint(
      "snapmaker_orca",
      "Snapmaker Orca",
      false,
      "orca_slicer",
      "OrcaSlicer",
      (key) => ({
        slicer_preferred_mismatch:
          "Current export format targets {expected}, but the action bar is set to {actual}",
        slicer_preferred_missing:
          "Current export format targets {name}, but the matching slicer is not detected on this device",
      }[key] ?? key),
    );

    expect(hint).toBe(
      "Current export format targets Snapmaker Orca, but the matching slicer is not detected on this device",
    );
  });
});


// ========== Property 4: SlicerSelector 按钮文案反映 3MF 状态 ==========

import { getButtonLabel } from "../components/sections/SlicerSelector";

/** Mock t function that returns Chinese translations for slicer keys */
const mockT = (key: string): string => {
  const map: Record<string, string> = {
    slicer_open_in: "在 {name} 中打开",
    slicer_generate_open_in: "生成并在 {name} 中打开",
    slicer_download_3mf: "下载 3MF",
    slicer_generate_download: "生成并下载",
  };
  return map[key] ?? key;
};

/**
 * Feature: slicer-launch-integration, Property 4: SlicerSelector 按钮文案反映 3MF 状态
 * **Validates: Requirements 3.2**
 *
 * For any 组合状态 (hasSlicers, threemfDiskPath)：
 * - hasSlicers=true 且 threemfDiskPath 非 null → "在 {name} 中打开"
 * - hasSlicers=true 且 threemfDiskPath 为 null → "生成并在 {name} 中打开"
 * - hasSlicers=false 且 threemfDiskPath 非 null → "下载 3MF"
 * - hasSlicers=false 且 threemfDiskPath 为 null → "生成并下载"
 */
describe("Property 4: SlicerSelector 按钮文案反映 3MF 状态", () => {
  it.each([
    [true, "/tmp/out.3mf", "OrcaSlicer", "在 OrcaSlicer 中打开"],
    [true, null, "OrcaSlicer", "生成并在 OrcaSlicer 中打开"],
    [true, null, null, "生成并在  中打开"],
    [false, "/tmp/out.3mf", "OrcaSlicer", "下载 3MF"],
    [false, "/tmp/out.3mf", null, "下载 3MF"],
    [false, null, "OrcaSlicer", "生成并下载"],
    [false, null, null, "生成并下载"],
  ] as const)(
    "hasSlicers=%s, threemfDiskPath=%j, name=%j -> %s",
    (hasSlicers, diskPath, name, expected) => {
      expect(getButtonLabel(hasSlicers, diskPath, name, mockT)).toBe(expected);
    },
  );
});
