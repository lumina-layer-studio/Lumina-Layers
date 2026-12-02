import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createLuminaBoxBlackWhitePair, createLuminaBoxMaterialDataset, listLuminaBoxBackingMaterials,
  type LuminaBoxMaterialDataset } from "../api/luminaBoxMaterials";
import { listBackedGradientDatasets } from "../api/luminaBoxBackedGradient";
import { useLuminaBoxMaterialSetup } from "../hooks/useLuminaBoxMaterialSetup";

vi.mock("../api/luminaBoxMaterials", async (original) => ({ ...await original<typeof import("../api/luminaBoxMaterials")>(),
  createLuminaBoxBlackWhitePair: vi.fn(), createLuminaBoxMaterialDataset: vi.fn(), listLuminaBoxBackingMaterials: vi.fn() }));
vi.mock("../api/luminaBoxBackedGradient", async (original) => ({ ...await original<typeof import("../api/luminaBoxBackedGradient")>(), listBackedGradientDatasets: vi.fn() }));
const ready = [
  { material_id: "white-actual", name: "White PLA", role: "W" as const, status: "ready" as const },
  { material_id: "black-actual", name: "Black PLA", role: "K" as const, status: "ready" as const },
];
beforeEach(() => { localStorage.clear(); vi.clearAllMocks(); vi.mocked(listLuminaBoxBackingMaterials).mockResolvedValue(ready); });
afterEach(cleanup);

describe("human material setup", () => {
  it("starts with a blank user name and creates a new identity using the actual chosen backings", async () => {
    localStorage.setItem("lumina-box-backed-gradient-draft-v1", JSON.stringify({ datasetId: "old-test-record" }));
    const dataset = { dataset_id: "new-blue" } as LuminaBoxMaterialDataset;
    vi.mocked(createLuminaBoxMaterialDataset).mockResolvedValue(dataset);
    const hook = renderHook(useLuminaBoxMaterialSetup);
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    expect(hook.result.current.draft.name).toBe("");
    expect(hook.result.current.canCreate).toBe(false);
    act(() => { hook.result.current.update("name", " 我的天空蓝 "); hook.result.current.update("brand", "测试品牌"); hook.result.current.update("material_type", "PETG"); });
    let result;
    await act(async () => { result = await hook.result.current.create(); });
    expect(createLuminaBoxMaterialDataset).toHaveBeenCalledWith({ name: "我的天空蓝", brand: "测试品牌", material_type: "PETG",
      white_backing_id: "white-actual", black_backing_id: "black-actual" });
    expect(result).toEqual({ dataset, partner: undefined });
  });

  it("auto-selects the latest ready backing pair when multiple exist and persists manual switches independently", async () => {
    vi.mocked(listLuminaBoxBackingMaterials).mockResolvedValue([
      { material_id: "white-old", name: "White Old", role: "W", status: "ready", updated_at: "2026-11-01T00:00:00Z" },
      { material_id: "white-latest", name: "White Latest", role: "W", status: "ready", updated_at: "2026-12-01T00:00:00Z" },
      { material_id: "black-old", name: "Black Old", role: "K", status: "ready", updated_at: "2026-11-01T00:00:00Z" },
      { material_id: "black-latest", name: "Black Latest", role: "K", status: "ready", updated_at: "2026-12-01T00:00:00Z" },
    ]);
    const hook = renderHook(useLuminaBoxMaterialSetup);
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    expect(hook.result.current.draft.whiteId).toBe("white-latest");
    expect(hook.result.current.draft.blackId).toBe("black-latest");
    expect(hook.result.current.validBackings).toBe(true);

    act(() => {
      hook.result.current.update("name", "自定义珠光色");
      hook.result.current.update("whiteId", "white-old");
    });
    expect(hook.result.current.canCreate).toBe(true);
    hook.unmount();

    // Even if the form draft is cleared, independent backing memory restores white-old / black-latest.
    localStorage.removeItem("lumina-box-new-material-v1");
    const restored = renderHook(useLuminaBoxMaterialSetup);
    await waitFor(() => expect(restored.result.current.loading).toBe(false));
    expect(restored.result.current.draft.whiteId).toBe("white-old");
    expect(restored.result.current.draft.blackId).toBe("black-latest");
    expect(restored.result.current.validBackings).toBe(true);
  });

  it("remembers and selects a newly measured black/white backing pair after nextMaterial()", async () => {
    const whitePairDataset = {
      dataset_id: "ds-w-new",
      workflow: {
        kind: "backing_material",
        material_symbol: "W",
        backing_material_id: "white-new",
        opposite_material_id: "black-new",
      },
    } as LuminaBoxMaterialDataset;
    vi.mocked(createLuminaBoxBlackWhitePair).mockResolvedValue(whitePairDataset);
    vi.mocked(listBackedGradientDatasets).mockResolvedValue([whitePairDataset]);

    const hook = renderHook(useLuminaBoxMaterialSetup);
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    expect(hook.result.current.draft.whiteId).toBe("white-actual");

    act(() => {
      hook.result.current.setMode("backings");
      hook.result.current.update("whiteName", "新白底");
      hook.result.current.update("blackName", "新黑底");
    });
    await act(async () => { await hook.result.current.create(); });

    // Once the newly measured pair becomes ready on the backend, nextMaterial() selects it automatically.
    vi.mocked(listLuminaBoxBackingMaterials).mockResolvedValue([
      ...ready,
      { material_id: "white-new", name: "新白底", role: "W", status: "ready", updated_at: "2026-12-02T10:00:00Z" },
      { material_id: "black-new", name: "新黑底", role: "K", status: "ready", updated_at: "2026-12-02T10:00:00Z" },
    ]);
    act(() => hook.result.current.nextMaterial());
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    expect(hook.result.current.mode).toBe("material");
    expect(hook.result.current.draft.whiteId).toBe("white-new");
    expect(hook.result.current.draft.blackId).toBe("black-new");
    expect(hook.result.current.validBackings).toBe(true);
  });

  it("ignores an older response and preserves a cleared backing across reloads", async () => {
    let release!: (items: typeof ready) => void;
    vi.mocked(listLuminaBoxBackingMaterials).mockImplementationOnce(() => new Promise(resolve => { release = resolve; }));
    const hook = renderHook(useLuminaBoxMaterialSetup);
    await act(async () => hook.result.current.refresh());
    act(() => hook.result.current.update("whiteId", ""));
    await act(async () => release([]));
    expect(hook.result.current.backings).toHaveLength(2);
    hook.unmount();
    const restored = renderHook(useLuminaBoxMaterialSetup);
    await waitFor(() => expect(restored.result.current.loading).toBe(false));
    expect(restored.result.current.draft).toMatchObject({ whiteId: "", blackId: "black-actual" });
  });

  it("does not hand a completed create to a departed guide", async () => {
    let release!: (dataset: LuminaBoxMaterialDataset) => void;
    vi.mocked(createLuminaBoxMaterialDataset).mockImplementation(() => new Promise(resolve => { release = resolve; }));
    const hook = renderHook(useLuminaBoxMaterialSetup);
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    act(() => hook.result.current.update("name", "Blue"));
    let result!: ReturnType<typeof hook.result.current.create>;
    act(() => { result = hook.result.current.create(); });
    hook.unmount();
    release({ dataset_id: "late" } as LuminaBoxMaterialDataset);
    expect(await result).toBeNull();
  });

  it("retries reading a newly created pair without creating duplicate materials", async () => {
    const white = { dataset_id: "white-new", workflow: { kind: "backing_material", material_symbol: "W", backing_material_id: "w", opposite_material_id: "k" } } as LuminaBoxMaterialDataset;
    const black = { dataset_id: "black-new", workflow: { kind: "backing_material", material_symbol: "K", backing_material_id: "k", opposite_material_id: "w" } } as LuminaBoxMaterialDataset;
    vi.mocked(listLuminaBoxBackingMaterials).mockResolvedValue([{ role: "K", name: "K", status: "draft", material_id: "k", dataset_id: "black-new" }]);
    vi.mocked(createLuminaBoxBlackWhitePair).mockResolvedValue(white);
    vi.mocked(listBackedGradientDatasets).mockRejectedValueOnce(new Error("network")).mockResolvedValueOnce([white, { ...black, dataset_id: "other-version" }, black]);
    const hook = renderHook(useLuminaBoxMaterialSetup);
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    act(() => { hook.result.current.setMode("backings"); hook.result.current.update("whiteName", "我的白料"); hook.result.current.update("blackName", "我的黑料"); });
    await act(async () => { await hook.result.current.create(); });
    expect(hook.result.current.error).toBe("box_setup_create_failed");
    let result;
    await act(async () => { result = await hook.result.current.create(); });
    expect(createLuminaBoxBlackWhitePair).toHaveBeenCalledTimes(1);
    expect(result).toEqual({ dataset: white, partner: black });
  });

});
