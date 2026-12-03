import { act, renderHook, waitFor } from "@testing-library/react";
import { zlibSync } from "fflate";
import { describe, expect, it, vi } from "vitest";
import apiClient from "../api/client";
import { fetchReliefWallLayers } from "../api/reliefSidewall";
import { useReliefWallLayers } from "../stores/converter/useReliefWallLayers";

const packed = (values: number[]) => btoa(String.fromCharCode(...zlibSync(Uint8Array.from(values))));
const data = {
  session_id: "a", editor_content_revision: 1, encoding: "base64+zlib",
  grid_width: 2, grid_height: 1, atlas_width: 1, atlas_height: 1, layer_count: 1,
  backing_rgba: [23, 42, 61, 255], backing_slot: 2, optical_thickness_mm: 0.16, layer_height_mm: 0.16,
  rgba: packed([255, 64, 0, 255]), cell_indices: packed([0, 0]), recipe_colors: ["c21648"],
};

describe("committed sidewall transport", () => {
  it("decodes both compact buffers and checks session, revision and dimensions", async () => {
    const get = vi.spyOn(apiClient, "get").mockResolvedValue({ data });
    const signal = new AbortController().signal;
    const result = await fetchReliefWallLayers("a", 1, 2, signal);
    expect([...result.rgba]).toEqual([255, 64, 0, 255]);
    expect([...result.cell_indices!]).toEqual([0, 0]);
    expect(get).toHaveBeenCalledWith("/convert/relief-sidewall-layers/a", expect.objectContaining({
      params: { editor_content_revision: 1, backing_slot: 2 }, signal,
    }));
    await expect(fetchReliefWallLayers("old", 1, 2, signal)).rejects.toThrow();
    await expect(fetchReliefWallLayers("a", 2, 2, signal)).rejects.toThrow();
    get.mockResolvedValue({ data: { ...data, atlas_width: 2 } });
    await expect(fetchReliefWallLayers("a", 1, 2, signal)).rejects.toThrow();
    get.mockRestore();
  });

  it("drops old pixels immediately on edit, backing change, failure, image switch and unmount", async () => {
    let settleEdit!: (value: unknown) => void;
    const get = vi.spyOn(apiClient, "get").mockResolvedValueOnce({ data })
      .mockImplementationOnce(() => new Promise((resolve) => { settleEdit = resolve; }))
      .mockRejectedValueOnce(new Error("Preview expired"))
      .mockResolvedValueOnce({ data: { ...data, session_id: "b", editor_content_revision: 0, backing_slot: 1 } });
    const hook = renderHook(({ id, revision, backing }) => useReliefWallLayers(id, revision, backing),
      { initialProps: { id: "a", revision: 1, backing: 2, height: 14 } });
    await waitFor(() => expect(hook.result.current?.session_id).toBe("a"));
    hook.rerender({ id: "a", revision: 1, backing: 2, height: 12 });
    expect(get).toHaveBeenCalledTimes(1);
    hook.rerender({ id: "a", revision: 2, backing: 2, height: 12 });
    expect(hook.result.current).toBeNull();
    hook.rerender({ id: "a", revision: 2, backing: 1, height: 12 });
    expect(get.mock.calls[1][1]?.signal?.aborted).toBe(true);
    await act(async () => settleEdit({ data: { ...data, editor_content_revision: 2 } }));
    expect(hook.result.current).toBeNull();
    hook.rerender({ id: "b", revision: 0, backing: 1, height: 12 });
    await waitFor(() => expect(hook.result.current?.session_id).toBe("b"));
    hook.unmount();
    expect(get.mock.calls[3][1]?.signal?.aborted).toBe(true);
    get.mockRestore();
  });
});
