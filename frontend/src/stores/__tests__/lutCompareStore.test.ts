import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.hoisted(() => vi.resetModules());

import { fetchLutList } from "../../api/converter";
import { compareLuts, fetchLutInfo } from "../../api/lut";
import { ColorMode, type CompareResponse, type LutInfoResponse } from "../../api/types";
import { tRuntime } from "../../i18n/runtime";
import { useLutCompareStore } from "../lutCompareStore";

vi.mock("../../api/lut", () => ({
  compareLuts: vi.fn(),
  fetchLutInfo: vi.fn(),
}));

vi.mock("../../api/converter", () => ({
  fetchLutList: vi.fn(),
  convertPreview: vi.fn(),
  convertGenerate: vi.fn(),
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

afterAll(() => vi.resetModules());

describe("LUT comparison selection ownership", () => {
  afterEach(() => {
    useLutCompareStore.setState(useLutCompareStore.getInitialState());
    vi.resetAllMocks();
  });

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

function makeAxiosLikeError(
  message: string,
  status: number,
  data: unknown,
): Error & { response: { status: number; data: unknown; headers: Record<string, string> } } {
  return Object.assign(new Error(message), {
    response: { status, data, headers: {} },
  });
}

function expectVisibleErrorLanguage(error: string | null): void {
  expect(error).toBeTruthy();
  expect(error).not.toMatch(/Request failed/i);
  expect(error).not.toMatch(/status code\s+\d{3}/i);
}

function expectMissingLutMessage(error: string | null): void {
  expect(error).toBe(tRuntime("lut_error_missing_refresh"));
  expect(error).not.toMatch(/LUT not found/i);
}

describe("useLutCompareStore error messages", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useLutCompareStore.setState({
      lutList: [],
      lutListLoading: false,
      lutAName: "",
      lutBName: "",
      lutAInfo: null,
      lutBInfo: null,
      lutAInfoLoading: false,
      lutBInfoLoading: false,
      comparing: false,
      compareResult: null,
      error: null,
    });
  });

  it("clears stale list-load errors after a successful retry", async () => {
    vi.mocked(fetchLutList).mockRejectedValueOnce(new Error("first load failed"));
    await useLutCompareStore.getState().fetchLutList();

    expect(useLutCompareStore.getState().error).toBe("first load failed");

    vi.mocked(fetchLutList).mockResolvedValueOnce({
      luts: [
        { name: "LUT A", color_mode: ColorMode.FOUR_COLOR_RYBW, path: "/fake/a.json" },
      ],
    });
    await useLutCompareStore.getState().fetchLutList();

    const state = useLutCompareStore.getState();
    expect(state.error).toBeNull();
    expect(state.lutList).toHaveLength(1);
    expect(state.lutList[0].name).toBe("LUT A");
  });

  it("normalizes list load status errors", async () => {
    vi.mocked(fetchLutList).mockRejectedValueOnce(
      new Error("Request failed with status code 500"),
    );

    await useLutCompareStore.getState().fetchLutList();

    expectVisibleErrorLanguage(useLutCompareStore.getState().error);
  });

  it("normalizes LUT info status errors", async () => {
    vi.mocked(fetchLutInfo).mockRejectedValueOnce(
      new Error("Request failed with status code 402"),
    );

    await useLutCompareStore.getState().selectLutA("LUT A");

    expectVisibleErrorLanguage(useLutCompareStore.getState().error);
  });

  it("normalizes missing LUT A backend details", async () => {
    vi.mocked(fetchLutInfo).mockRejectedValueOnce(
      makeAxiosLikeError(
        "Request failed with status code 404",
        404,
        { detail: "LUT not found: stale-a" },
      ),
    );

    await useLutCompareStore.getState().selectLutA("stale-a");

    expectMissingLutMessage(useLutCompareStore.getState().error);
  });

  it("normalizes second LUT info status errors", async () => {
    vi.mocked(fetchLutInfo).mockRejectedValueOnce(
      new Error("Request failed with status code 500"),
    );

    await useLutCompareStore.getState().selectLutB("LUT B");

    expectVisibleErrorLanguage(useLutCompareStore.getState().error);
  });

  it("normalizes missing LUT B backend details", async () => {
    vi.mocked(fetchLutInfo).mockRejectedValueOnce(
      makeAxiosLikeError(
        "Request failed with status code 404",
        404,
        { detail: "LUT not found: stale-b" },
      ),
    );

    await useLutCompareStore.getState().selectLutB("stale-b");

    expectMissingLutMessage(useLutCompareStore.getState().error);
  });

  it("normalizes compare status errors", async () => {
    vi.mocked(compareLuts).mockRejectedValueOnce(
      new Error("Request failed with status code 500"),
    );
    useLutCompareStore.setState({
      lutAName: "LUT A",
      lutBName: "LUT B",
    });

    await useLutCompareStore.getState().executeCompare();

    expectVisibleErrorLanguage(useLutCompareStore.getState().error);
  });

  it("normalizes missing LUT backend details from compare failures", async () => {
    vi.mocked(compareLuts).mockRejectedValueOnce(
      makeAxiosLikeError(
        "Request failed with status code 404",
        404,
        { detail: "LUT not found: stale-compare" },
      ),
    );
    useLutCompareStore.setState({
      lutAName: "LUT A",
      lutBName: "stale-compare",
    });

    await useLutCompareStore.getState().executeCompare();

    expectMissingLutMessage(useLutCompareStore.getState().error);
  });
});
