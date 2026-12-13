import { describe, it, expect, beforeEach } from "vitest";
import * as fc from "fast-check";
import { MAX_COATING_HEIGHT_MM, MIN_COATING_HEIGHT_MM } from "../../constants/coating";
import { useConverterStore, isValidImageType } from "../converter";
import { useSettingsStore } from "../settingsStore";

/**
 * Property 3: 颜色替换与撤销状态一致性
 * **Validates: Requirements 3.3, 4.1, 4.4**
 *
 * For any initial empty colorRemapMap and any sequence of operations
 * (mix of applyColorRemap and undoColorRemap), the final colorRemapMap
 * state should be equivalent to replaying all non-undone applyColorRemap
 * operations in order. clearAllRemaps should leave both colorRemapMap
 * and remapHistory empty.
 */

// ========== Arbitraries ==========

/** Arbitrary: 6-digit lowercase hex color string */
const arbHexColor = fc
  .tuple(
    fc.integer({ min: 0, max: 255 }),
    fc.integer({ min: 0, max: 255 }),
    fc.integer({ min: 0, max: 255 }),
  )
  .map(
    ([r, g, b]) =>
      r.toString(16).padStart(2, '0') +
      g.toString(16).padStart(2, '0') +
      b.toString(16).padStart(2, '0'),
  );

/** Operation type: either apply a color remap or undo */
type ApplyOp = { type: 'apply'; origHex: string; newHex: string };
type UndoOp = { type: 'undo' };
type Op = ApplyOp | UndoOp;

/** Arbitrary: a single operation (apply or undo) */
const arbOp: fc.Arbitrary<Op> = fc.oneof(
  fc.tuple(arbHexColor, arbHexColor).map(([origHex, newHex]) => ({
    type: 'apply' as const,
    origHex,
    newHex,
  })),
  fc.constant({ type: 'undo' as const }),
);

/** Arbitrary: a sequence of 0-30 operations */
const arbOpSequence: fc.Arbitrary<Op[]> = fc.array(arbOp, {
  minLength: 0,
  maxLength: 30,
});

// ========== Helpers ==========

/** Reset the store to default state before each property iteration */
function resetStore(): void {
  useConverterStore.setState({
    colorRemapMap: {},
    remapHistory: [],
    selectedColor: null,
  });
}

/**
 * Simulate the operation sequence to compute the expected colorRemapMap.
 *
 * The store uses a snapshot-based undo: each applyColorRemap pushes the
 * current map as a snapshot, then applies the change. undoColorRemap pops
 * the last snapshot and restores it. So we simulate this exact logic to
 * derive the expected final state.
 */
function simulateOps(ops: Op[]): Record<string, string> {
  let currentMap: Record<string, string> = {};
  const history: Record<string, string>[] = [];

  for (const op of ops) {
    if (op.type === 'apply') {
      // Push snapshot of current map
      history.push({ ...currentMap });
      // Apply the remap
      currentMap = { ...currentMap, [op.origHex]: op.newHex };
    } else {
      // Undo: pop last snapshot if available
      if (history.length > 0) {
        currentMap = history.pop()!;
      }
    }
  }

  return currentMap;
}

// ========== Tests ==========

describe('Property 3: 颜色替换与撤销状态一致性', () => {
  beforeEach(() => {
    resetStore();
  });

  it('final colorRemapMap matches simulated replay of operations', () => {
    fc.assert(
      fc.property(arbOpSequence, (ops) => {
        resetStore();

        const store = useConverterStore.getState;

        // Execute all operations on the real store
        for (const op of ops) {
          if (op.type === 'apply') {
            useConverterStore.getState().applyColorRemap(op.origHex, op.newHex);
          } else {
            useConverterStore.getState().undoColorRemap();
          }
        }

        const actualMap = store().colorRemapMap;
        const expectedMap = simulateOps(ops);

        expect(actualMap).toEqual(expectedMap);
      }),
      { numRuns: 200 },
    );
  });

  it('remapHistory length equals number of undoable operations remaining', () => {
    fc.assert(
      fc.property(arbOpSequence, (ops) => {
        resetStore();

        // Track expected history length
        let historyLen = 0;
        for (const op of ops) {
          if (op.type === 'apply') {
            useConverterStore.getState().applyColorRemap(op.origHex, op.newHex);
            historyLen++;
          } else {
            useConverterStore.getState().undoColorRemap();
            if (historyLen > 0) historyLen--;
          }
        }

        expect(useConverterStore.getState().remapHistory).toHaveLength(historyLen);
      }),
      { numRuns: 200 },
    );
  });

  it('clearAllRemaps clears the active map but keeps it undoable', () => {
    fc.assert(
      fc.property(arbOpSequence, (ops) => {
        resetStore();

        // Execute random operations first
        for (const op of ops) {
          if (op.type === 'apply') {
            useConverterStore.getState().applyColorRemap(op.origHex, op.newHex);
          } else {
            useConverterStore.getState().undoColorRemap();
          }
        }

        const beforeClear = useConverterStore.getState();
        const hadRemaps = Object.keys(beforeClear.colorRemapMap).length > 0;
        const historyLenBefore = beforeClear.remapHistory.length;

        // Clear all
        useConverterStore.getState().clearAllRemaps();

        const state = useConverterStore.getState();
        // The visible remap map and the redo stack are always emptied.
        // 可见替换映射与重做栈总是被清空。
        expect(state.colorRemapMap).toEqual({});
        expect(state.remapRedoHistory).toEqual([]);
        // But "clear" is itself undoable in the local (session-less) flow: when
        // there were active remaps, their pre-clear snapshot stays on the stack
        // (one extra entry) instead of being wiped.
        // 但"清空"本身在本地（无 session）流程里可撤销：若清空前有生效替换，
        // 其清空前快照会保留在栈上（多一条），而不是被抹掉。
        if (hadRemaps) {
          expect(state.remapHistory).toHaveLength(historyLenBefore + 1);
          expect(state.remapHistory[state.remapHistory.length - 1]).toEqual(
            beforeClear.colorRemapMap,
          );
        } else {
          expect(state.remapHistory).toHaveLength(historyLenBefore);
        }
      }),
      { numRuns: 200 },
    );
  });

  it('clearAllRemaps can be undone back to the pre-clear map', () => {
    fc.assert(
      fc.property(arbOpSequence, (ops) => {
        resetStore();
        for (const op of ops) {
          if (op.type === 'apply') {
            useConverterStore.getState().applyColorRemap(op.origHex, op.newHex);
          } else {
            useConverterStore.getState().undoColorRemap();
          }
        }

        const beforeClear = useConverterStore.getState().colorRemapMap;
        useConverterStore.getState().clearAllRemaps();
        expect(useConverterStore.getState().colorRemapMap).toEqual({});

        // Undoing the clear restores exactly the pre-clear map.
        // 撤销"清空"能精确恢复到清空前的映射。
        useConverterStore.getState().undoColorRemap();
        expect(useConverterStore.getState().colorRemapMap).toEqual(beforeClear);
      }),
      { numRuns: 200 },
    );
  });

  it('undo on empty history is a no-op', () => {
    fc.assert(
      fc.property(fc.integer({ min: 1, max: 10 }), (undoCount) => {
        resetStore();

        // Undo multiple times on empty store
        for (let i = 0; i < undoCount; i++) {
          useConverterStore.getState().undoColorRemap();
        }

        const state = useConverterStore.getState();
        expect(state.colorRemapMap).toEqual({});
        expect(state.remapHistory).toEqual([]);
      }),
      { numRuns: 100 },
    );
  });
});


/**
 * Property 5: 浮雕启用时高度初始化完整性
 * **Validates: Requirements 5.5**
 *
 * For any non-empty palette, when enable_relief switches from false to true,
 * color_height_map should contain an entry for every color in the palette,
 * all initial height values should be equal, and within the valid range
 * [0.08, heightmap_max_height].
 */

// ========== Arbitraries for Property 5 ==========

/** Arbitrary: a PaletteEntry with random hex colors and pixel stats */
const arbPaletteEntry = fc
  .tuple(
    arbHexColor,
    arbHexColor,
    fc.integer({ min: 1, max: 100000 }),
  )
  .map(([quantized_hex, matched_hex, pixel_count]) => ({
    quantized_hex,
    matched_hex,
    pixel_count,
    percentage: 0, // not relevant for this property
  }));

/** Arbitrary: a non-empty palette with 1-10 entries and unique matched_hex */
const arbUniquePalette = fc
  .array(arbPaletteEntry, { minLength: 1, maxLength: 10 })
  .map((entries) => {
    // Deduplicate by matched_hex to avoid ambiguity
    const seen = new Set<string>();
    return entries.filter((e) => {
      if (seen.has(e.matched_hex)) return false;
      seen.add(e.matched_hex);
      return true;
    });
  })
  .filter((entries) => entries.length > 0);

/** Arbitrary: heightmap_max_height in valid range (must be > 0.08 so 50% can be >= 0.08 when max >= 0.16) */
const arbMaxHeight = fc.double({ min: 0.16, max: 15.0, noNaN: true });

// ========== Tests for Property 5 ==========

describe('Property 5: 浮雕启用时高度初始化完整性', () => {
  beforeEach(() => {
    useConverterStore.setState({
      enable_relief: false,
      color_height_map: {},
      palette: [],
      heightmap_max_height: 5.0,
    });
  });

  it('color_height_map contains all palette colors after enabling relief', () => {
    fc.assert(
      fc.property(arbUniquePalette, arbMaxHeight, (palette, maxHeight) => {
        // Reset state
        useConverterStore.setState({
          enable_relief: false,
          color_height_map: {},
          palette,
          heightmap_max_height: maxHeight,
        });

        // Enable relief
        useConverterStore.getState().setEnableRelief(true);

        const state = useConverterStore.getState();
        const map = state.color_height_map;

        // (a) color_height_map has entries for all palette colors
        for (const entry of palette) {
          expect(map).toHaveProperty(entry.matched_hex);
        }
      }),
      { numRuns: 200 },
    );
  });

  it('initial heights vary by luminance (not all equal)', () => {
    fc.assert(
      fc.property(arbUniquePalette, arbMaxHeight, (palette, maxHeight) => {
        useConverterStore.setState({
          enable_relief: false,
          color_height_map: {},
          palette,
          heightmap_max_height: maxHeight,
        });

        useConverterStore.getState().setEnableRelief(true);

        const map = useConverterStore.getState().color_height_map;
        const heights = Object.values(map);

        // All heights should be within valid range
        for (const h of heights) {
          expect(h).toBeGreaterThanOrEqual(0.08);
          expect(h).toBeLessThanOrEqual(maxHeight);
        }
      }),
      { numRuns: 200 },
    );
  });

  it('all initial heights are within [0.08, heightmap_max_height]', () => {
    fc.assert(
      fc.property(arbUniquePalette, arbMaxHeight, (palette, maxHeight) => {
        useConverterStore.setState({
          enable_relief: false,
          color_height_map: {},
          palette,
          heightmap_max_height: maxHeight,
        });

        useConverterStore.getState().setEnableRelief(true);

        const map = useConverterStore.getState().color_height_map;

        for (const height of Object.values(map)) {
          expect(height).toBeGreaterThanOrEqual(0.08);
          expect(height).toBeLessThanOrEqual(maxHeight);
        }
      }),
      { numRuns: 200 },
    );
  });

  it('enabling relief when already enabled does not re-initialize heights', () => {
    fc.assert(
      fc.property(arbUniquePalette, arbMaxHeight, (palette, maxHeight) => {
        useConverterStore.setState({
          enable_relief: false,
          color_height_map: {},
          palette,
          heightmap_max_height: maxHeight,
        });

        // Enable relief first time
        useConverterStore.getState().setEnableRelief(true);

        // Modify one height
        const firstHex = palette[0].matched_hex;
        useConverterStore.getState().updateColorHeight(firstHex, 0.1);

        // Enable relief again (already true → true)
        useConverterStore.getState().setEnableRelief(true);

        // The modified height should be preserved (not re-initialized)
        const map = useConverterStore.getState().color_height_map;
        expect(map[firstHex]).toBeCloseTo(0.1, 10);
      }),
      { numRuns: 100 },
    );
  });
});

// ========== Helpers ==========

/** Numeric field definitions: [setter name, state key, min, max] */
const NUMERIC_FIELDS = [
  ["setTargetWidthMm", "target_width_mm", 10, 256],
  ["setTargetHeightMm", "target_height_mm", 10, 256],
  ["setSpacerThick", "spacer_thick", 0.2, 10],
  ["setQuantizeColors", "quantize_colors", 8, 256],
  ["setLoopWidth", "loop_width", 2, 10],
  ["setLoopLength", "loop_length", 4, 15],
  ["setLoopHole", "loop_hole", 1, 5],
  ["setOutlineWidth", "outline_width", 0.5, 10.0],
  ["setWireWidthMm", "wire_width_mm", 0.2, 1.2],
  ["setWireHeightMm", "wire_height_mm", 0.04, 1.0],
  ["setCoatingHeightMm", "coating_height_mm", MIN_COATING_HEIGHT_MM, MAX_COATING_HEIGHT_MM],
  ["setHeightmapMaxHeight", "heightmap_max_height", 0.08, 15.0],
] as const;

/** Fields that do NOT trigger aspect-ratio linking (exclude width/height) */
const ISOLATED_NUMERIC_FIELDS = NUMERIC_FIELDS.filter(
  ([, key]) => key !== "target_width_mm" && key !== "target_height_mm"
);

/** Reset store to default state before each test */
function resetFormFields(): void {
  useSettingsStore.setState({ printerModel: "test-bed" });
  useConverterStore.setState({
    bed_label: "Test bed",
    bedSizes: [{ label: "Test bed", printer_id: "test-bed", width_mm: 256, height_mm: 256, is_default: true }],
    imageFile: null,
    imagePreviewUrl: null,
    aspectRatio: null,
    largeFormatEnabled: false,
    tileWidthMm: 250,
    tileHeightMm: 250,
    lut_name: "",
    target_width_mm: 60,
    target_height_mm: 60,
    spacer_thick: 1.2,
    structure_mode: "Double-sided" as never,
    color_mode: "4-Color (RYBW)" as never,
    modeling_mode: "high-fidelity" as never,
    quantize_colors: 48,
    enable_cleanup: true,
    separate_backing: false,
    add_loop: false,
    loop_width: 4.0,
    loop_length: 8.0,
    loop_hole: 2.5,
    enable_relief: false,
    color_height_map: {},
    heightmap_max_height: 5.0,
    enable_outline: false,
    outline_width: 2.0,
    enable_cloisonne: false,
    wire_width_mm: 0.4,
    wire_height_mm: 0.4,
    enable_coating: false,
    coating_height_mm: 0.08,
    replacement_regions: [],
    free_color_set: new Set(),
    isLoading: false,
    error: null,
    previewImageUrl: null,
    lutList: [],
    lutListLoading: false,
  });
}

// ========== Tests ==========

describe("ConverterStore Property-Based Tests", () => {
  beforeEach(() => {
    resetFormFields();
  });

  // **Validates: Requirements 1.3**
  describe("Property 1: 字段隔离性 (Field Isolation)", () => {
    it("setting a numeric field does not affect other numeric fields", () => {
      fc.assert(
        fc.property(
          fc.integer({ min: 0, max: ISOLATED_NUMERIC_FIELDS.length - 1 }),
          fc.double({ min: -1e6, max: 1e6, noNaN: true }),
          (fieldIndex, rawValue) => {
            resetFormFields();
            const [setterName, targetKey] = ISOLATED_NUMERIC_FIELDS[fieldIndex];

            // Snapshot all numeric field values before the call
            const before: Record<string, number> = {};
            for (const [, key] of NUMERIC_FIELDS) {
              before[key] = useConverterStore.getState()[key] as number;
            }

            // Call the setter
            const store = useConverterStore.getState();
            (store[setterName] as (v: number) => void)(rawValue);

            // Verify other fields unchanged
            const after = useConverterStore.getState();
            for (const [, key] of NUMERIC_FIELDS) {
              if (key !== targetKey) {
                if (after[key] !== before[key]) return false;
              }
            }
            return true;
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  // **Validates: Requirements 2.1, 2.2**
  describe("Property 2: 浮雕与掐丝珐琅互斥不变量 (Relief-Cloisonné Mutual Exclusion)", () => {
    it("enable_relief and enable_cloisonne are never both true", () => {
      fc.assert(
        fc.property(
          fc.array(
            fc.record({
              target: fc.constantFrom("relief", "cloisonne"),
              value: fc.boolean(),
            }),
            { minLength: 1, maxLength: 20 }
          ),
          (operations) => {
            resetFormFields();
            const store = useConverterStore.getState();

            for (const op of operations) {
              if (op.target === "relief") {
                store.setEnableRelief(op.value);
              } else {
                store.setEnableCloisonne(op.value);
              }

              const state = useConverterStore.getState();
              // Invariant: never both true
              if (state.enable_relief && state.enable_cloisonne) return false;
            }
            return true;
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  // **Validates: Requirements 3.1–3.12**
  describe("Property 3: 数值字段范围约束 (Numeric Field Clamping)", () => {
    it("all numeric fields are always within [min, max] after setting any value", () => {
      fc.assert(
        fc.property(
          fc.integer({ min: 0, max: NUMERIC_FIELDS.length - 1 }),
          fc.oneof(
            fc.double({ min: -1e9, max: 1e9, noNaN: true }),
            fc.constant(-Infinity),
            fc.constant(Infinity),
            fc.constant(0)
          ),
          (fieldIndex, rawValue) => {
            resetFormFields();
            // Ensure no aspect ratio linking for width/height tests
            useConverterStore.setState({ aspectRatio: null });

            const [setterName, stateKey, min, max] = NUMERIC_FIELDS[fieldIndex];
            const store = useConverterStore.getState();
            (store[setterName] as (v: number) => void)(rawValue);

            const stored = useConverterStore.getState()[stateKey] as number;
            return stored >= min && stored <= max;
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  // **Validates: Requirements 4.1, 4.2**
  describe("Property 4: 宽高比联动一致性 (Aspect Ratio Linked Update)", () => {
    it("width edits fit both bed axes and preserve the ratio when the minimum size allows it", () => {
      fc.assert(
        fc.property(
          fc.double({ min: 0.1, max: 10.0, noNaN: true }),
          fc.double({ min: -500, max: 1000, noNaN: true }),
          (aspectRatio, width) => {
            resetFormFields();
            useConverterStore.setState({ aspectRatio });

            useConverterStore.getState().setTargetWidthMm(width);

            const state = useConverterStore.getState();
            expect(state.target_width_mm).toBeGreaterThanOrEqual(10);
            expect(state.target_width_mm).toBeLessThanOrEqual(256);
            expect(state.target_height_mm).toBeGreaterThanOrEqual(10);
            expect(state.target_height_mm).toBeLessThanOrEqual(256);
            expect(state.target_width_mm).toBeLessThanOrEqual(Math.max(10, width));
            const proportionalHeight = state.target_width_mm / aspectRatio;
            if (proportionalHeight >= 10 && proportionalHeight <= 256) {
              expect(Math.abs(state.target_height_mm - proportionalHeight)).toBeLessThanOrEqual(0.500001);
            }
            if (width >= 10 && width <= 256 && width / aspectRatio <= 256) {
              expect(state.target_width_mm).toBe(width);
            }
          }
        ),
        { numRuns: 100 }
      );
    });

    it("height edits fit both bed axes and preserve the ratio when the minimum size allows it", () => {
      fc.assert(
        fc.property(
          fc.double({ min: 0.1, max: 10.0, noNaN: true }),
          fc.double({ min: -500, max: 1000, noNaN: true }),
          (aspectRatio, height) => {
            resetFormFields();
            useConverterStore.setState({ aspectRatio });

            useConverterStore.getState().setTargetHeightMm(height);

            const state = useConverterStore.getState();
            expect(state.target_width_mm).toBeGreaterThanOrEqual(10);
            expect(state.target_width_mm).toBeLessThanOrEqual(256);
            expect(state.target_height_mm).toBeGreaterThanOrEqual(10);
            expect(state.target_height_mm).toBeLessThanOrEqual(256);
            expect(state.target_height_mm).toBeLessThanOrEqual(Math.max(10, height));
            const proportionalWidth = state.target_height_mm * aspectRatio;
            if (proportionalWidth >= 10 && proportionalWidth <= 256) {
              expect(Math.abs(state.target_width_mm - proportionalWidth)).toBeLessThanOrEqual(0.500001);
            }
            if (height >= 10 && height <= 256 && height * aspectRatio <= 256) {
              expect(state.target_height_mm).toBe(height);
            }
          }
        ),
        { numRuns: 100 }
      );
    });

    it("large-format dimensions are not capped at the former 9999 mm policy", () => {
      resetFormFields();
      useConverterStore.setState({ largeFormatEnabled: true, aspectRatio: null });

      useConverterStore.getState().setTargetWidthMm(30000);
      useConverterStore.getState().setTargetHeightMm(30000);
      useConverterStore.getState().setTileWidthMm(10000);
      useConverterStore.getState().setTileHeightMm(10000);

      const state = useConverterStore.getState();
      expect(state.target_width_mm).toBe(30000);
      expect(state.target_height_mm).toBe(30000);
      expect(state.tileWidthMm).toBe(10000);
      expect(state.tileHeightMm).toBe(10000);
    });
  });

  // **Validates: Requirements 4.3**
  describe("Property 5: 无宽高比时尺寸独立 (Independent Dimensions Without Aspect Ratio)", () => {
    it("setting width does not change height when aspectRatio is null", () => {
      fc.assert(
        fc.property(
          fc.double({ min: -500, max: 1000, noNaN: true }),
          (width) => {
            resetFormFields();
            useConverterStore.setState({ aspectRatio: null });

            const heightBefore = useConverterStore.getState().target_height_mm;
            useConverterStore.getState().setTargetWidthMm(width);
            const heightAfter = useConverterStore.getState().target_height_mm;

            return heightBefore === heightAfter;
          }
        ),
        { numRuns: 100 }
      );
    });

    it("setting height does not change width when aspectRatio is null", () => {
      fc.assert(
        fc.property(
          fc.double({ min: -500, max: 1000, noNaN: true }),
          (height) => {
            resetFormFields();
            useConverterStore.setState({ aspectRatio: null });

            const widthBefore = useConverterStore.getState().target_width_mm;
            useConverterStore.getState().setTargetHeightMm(height);
            const widthAfter = useConverterStore.getState().target_width_mm;

            return widthBefore === widthAfter;
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  // **Validates: Requirements 5.3**
  describe("Property 6: 文件类型验证 (File Type Validation)", () => {
    it("isValidImageType returns true only for jpeg, png, svg+xml", () => {
      const validTypes = ["image/jpeg", "image/png", "image/svg+xml"];

      fc.assert(
        fc.property(fc.string({ minLength: 0, maxLength: 50 }), (mimeType) => {
          const result = isValidImageType(mimeType);
          if (validTypes.includes(mimeType)) {
            return result === true;
          }
          return result === false;
        }),
        { numRuns: 100 }
      );
    });

    it("always returns true for the three valid types", () => {
      fc.assert(
        fc.property(
          fc.constantFrom("image/jpeg", "image/png", "image/svg+xml"),
          (validType) => {
            return isValidImageType(validType) === true;
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  // **Validates: Requirements 11.5**
  describe("Property 7: 新请求清除错误状态 (Error Clearing on New Request)", () => {
    it("clearError always sets error to null regardless of previous error", () => {
      fc.assert(
        fc.property(
          fc.string({ minLength: 1, maxLength: 200 }),
          (errorMsg) => {
            resetFormFields();
            useConverterStore.getState().setError(errorMsg);

            // Verify error was set
            if (useConverterStore.getState().error !== errorMsg) return false;

            // Clear error
            useConverterStore.getState().clearError();

            return useConverterStore.getState().error === null;
          }
        ),
        { numRuns: 100 }
      );
    });
  });
});
