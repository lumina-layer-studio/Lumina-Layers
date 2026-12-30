import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchSimilarRecipes } from "../../api/converter";
import type { SimilarRecipesResponse } from "../../api/types";
import { useSimilarRecipes } from "../useSimilarRecipes";

vi.mock("../../api/converter", () => ({ fetchSimilarRecipes: vi.fn() }));

function recipes(hex: string, channel: number): SimilarRecipesResponse {
  return {
    status: "success", target_color: hex, layer_order: "top_to_bottom", predictive_available: false,
    items: [{ hex, rgb: [255, 0, 0], cam16_ucs_distance: 0, recipe: [channel], source: "lut", in_image: false }],
  };
}

describe("similar recipe request ownership", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.resetAllMocks();
  });

  it("debounces drag updates and aborts the previous session before accepting a late response", async () => {
    const requests = vi.mocked(fetchSimilarRecipes);
    let finishOld!: (response: SimilarRecipesResponse) => void;
    requests.mockImplementationOnce(() => new Promise((resolve) => { finishOld = resolve; }));
    const latest = recipes("#ff0000", 2);
    requests.mockResolvedValueOnce(latest);
    const { result, rerender } = renderHook(
      ({ session, hex }) => useSimilarRecipes(session, hex, null),
      { initialProps: { session: "old", hex: "#112233" } },
    );
    await act(() => vi.advanceTimersByTimeAsync(100));
    rerender({ session: "old", hex: " #FF0000 " });
    await act(() => vi.advanceTimersByTimeAsync(100));
    expect(requests).not.toHaveBeenCalled();
    await act(() => vi.advanceTimersByTimeAsync(100));
    const [firstParams, firstSignal] = requests.mock.calls[0];
    expect(firstParams).toMatchObject({ session_id: "old", target_color: "#ff0000" });

    rerender({ session: "new", hex: "#ff0000" });
    expect(firstSignal?.aborted).toBe(true);
    expect(result.current).toEqual({ status: "loading", items: [] });
    await act(() => vi.advanceTimersByTimeAsync(200));
    expect(requests.mock.calls[1][0]).toMatchObject({ session_id: "new", target_color: "#ff0000" });
    await act(async () => finishOld(recipes("#ff0000", 0)));
    expect(result.current).toEqual({ status: "ready", items: latest.items });
  });

  it("clears suggestions when the reference becomes incomplete", async () => {
    vi.mocked(fetchSimilarRecipes).mockResolvedValue(recipes("#ff0000", 1));
    const { result, rerender } = renderHook(
      ({ hex }) => useSimilarRecipes("session", hex, "preview-1"),
      { initialProps: { hex: "#ff0000" } },
    );
    await act(() => vi.advanceTimersByTimeAsync(200));
    expect(result.current.status).toBe("ready");

    rerender({ hex: "#ff0" });
    await act(() => vi.advanceTimersByTimeAsync(200));
    expect(result.current).toEqual({ status: "idle", items: [] });
    expect(fetchSimilarRecipes).toHaveBeenCalledTimes(1);
  });
});
