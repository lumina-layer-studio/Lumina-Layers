import { afterAll, afterEach, describe, expect, it, vi } from "vitest";

vi.hoisted(() => vi.resetModules());

import { compareLuts, fetchLutInfo } from "../../api/lut";
import type { CompareResponse, LutInfoResponse } from "../../api/types";
import { useLutCompareStore } from "../lutCompareStore";

vi.mock("../../api/lut", () => ({
  compareLuts: vi.fn(),
  fetchLutInfo: vi.fn(),
}));

function lutInfo(name: string, color_count: number): LutInfoResponse {
  return { name, color_count, color_mode: "4-Color" };
}

function comparison(a: string, b: string, matched_recipe_count: number): CompareResponse {
  return {
    status: "success",
    message: "",
    lut_a_name: a,
    lut_b_name: b,
    lut_a_mode: "4-Color",
    lut_b_mode: "4-Color",
    stats: {
      matched_recipe_count,
      recipe_coverage_a: 1, recipe_coverage_b: 1,
      mean_delta_e00: 0, median_delta_e00: 0, p95_delta_e00: 0, max_delta_e00: 0,
      identical_rgb_count: matched_recipe_count, recipes_only_in_a: 0, recipes_only_in_b: 0,
    },
    warnings: [],
    worst_diffs: [],
  };
}

describe("LUT comparison selection ownership", () => {
  afterEach(() => {
    useLutCompareStore.setState(useLutCompareStore.getInitialState());
    vi.resetAllMocks();
  });
  afterAll(() => vi.resetModules());

  it.each(["selectLutA", "selectLutB"] as const)("ignores old LUT metadata after an A–B–A sequence in %s", async (select) => {
    let finishFirst!: (info: LutInfoResponse) => void;
    vi.mocked(fetchLutInfo)
      .mockImplementationOnce(() => new Promise((resolve) => { finishFirst = resolve; }))
      .mockResolvedValueOnce(lutInfo("B", 256))
      .mockResolvedValueOnce(lutInfo("A", 1024));
    const first = useLutCompareStore.getState()[select]("A");
    await useLutCompareStore.getState()[select]("B");
    await useLutCompareStore.getState()[select]("A");
    finishFirst(lutInfo("A", 32));
    await first;

    const info = select === "selectLutA" ? useLutCompareStore.getState().lutAInfo : useLutCompareStore.getState().lutBInfo;
    expect(info).toEqual(lutInfo("A", 1024));
  });

  it("drops a comparison when either of the selected LUTs changes", async () => {
    vi.mocked(fetchLutInfo).mockImplementation(async (name) => lutInfo(name, 32));
    const actions = useLutCompareStore.getState();
    await actions.selectLutA("A");
    await actions.selectLutB("B");
    let finishComparison!: (result: CompareResponse) => void;
    vi.mocked(compareLuts).mockImplementationOnce(() => new Promise((resolve) => { finishComparison = resolve; }));

    const running = actions.executeCompare();
    expect(useLutCompareStore.getState().comparing).toBe(true);
    await actions.selectLutB("C");
    finishComparison(comparison("A", "B", 30));
    await running;

    expect(useLutCompareStore.getState()).toMatchObject({
      lutAName: "A", lutBName: "C", comparing: false, compareResult: null, error: null,
    });
  });

  it("preserves the newer comparison when an overlapping older one rejects", async () => {
    vi.mocked(fetchLutInfo).mockImplementation(async (name) => lutInfo(name, 32));
    const actions = useLutCompareStore.getState();
    await actions.selectLutA("A");
    await actions.selectLutB("B");
    let failFirst!: (error: Error) => void;
    const current = comparison("A", "B", 21);
    vi.mocked(compareLuts)
      .mockImplementationOnce(() => new Promise((_resolve, reject) => { failFirst = reject; }))
      .mockResolvedValueOnce(current);
    const first = actions.executeCompare();
    await actions.executeCompare();
    failFirst(new Error("Old comparison timed out"));
    await first;

    expect(useLutCompareStore.getState()).toMatchObject({ compareResult: current, comparing: false, error: null });
  });
});
