import { beforeEach, expect, it, vi } from "vitest";
import { finishGuideProfiles } from "../api/luminaBoxGuideFit";
import { loadBackedGradientDataset } from "../api/luminaBoxBackedGradient";
import * as api from "../api/luminaBoxMaterials";
vi.mock("../api/luminaBoxBackedGradient", () => ({ loadBackedGradientDataset: vi.fn() }));
vi.mock("../api/luminaBoxMaterials", () => ({
  listLuminaBoxMaterialFits: vi.fn(), loadLuminaBoxMaterialFit: vi.fn(), loadLuminaBoxMaterialFitResult: vi.fn(),
  saveLuminaBoxMaterialArchive: vi.fn(), startLuminaBoxMaterialFit: vi.fn(),
}));
const dataset = { dataset_id: "d", revision: 1, name: "Blue", workflow: { kind: "material", material_symbol: "B", reference_id: "ref" } } as api.LuminaBoxMaterialDataset;
const fit = { fit_id: "f", dataset_revision: 1, status: "complete", fit_mode: "material" } as api.LuminaBoxMaterialFitRun;
const finish = () => finishGuideProfiles(["d"], new AbortController().signal);
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(loadBackedGradientDataset).mockResolvedValue(dataset);
  vi.mocked(api.listLuminaBoxMaterialFits).mockResolvedValue([]);
  vi.mocked(api.startLuminaBoxMaterialFit).mockResolvedValue(fit);
  vi.mocked(api.loadLuminaBoxMaterialFitResult).mockResolvedValue({ status: "complete" });
});
it("reports waiting for the opposite backing without claiming publication", async () => {
  vi.mocked(api.loadLuminaBoxMaterialFitResult).mockResolvedValue({ status: "awaiting_opposite" });
  expect(await finish()).toBe("awaiting");
  expect(api.saveLuminaBoxMaterialArchive).not.toHaveBeenCalled();
});
it("starts a fresh run for a nonconverged historical result and archives the successful fit", async () => {
  vi.mocked(api.listLuminaBoxMaterialFits).mockResolvedValue([fit]);
  vi.mocked(api.loadLuminaBoxMaterialFitResult).mockResolvedValueOnce({ status: "not_converged" });
  expect(await finish()).toBe("archived");
  expect(api.startLuminaBoxMaterialFit).toHaveBeenCalledOnce();
  expect(api.saveLuminaBoxMaterialArchive).toHaveBeenCalledOnce();
});
it("keeps a conflict visible without replacing an existing archive", async () => {
  vi.mocked(api.saveLuminaBoxMaterialArchive).mockRejectedValue({ response: { status: 409 } });
  await expect(finish()).rejects.toThrow("box_guide_archive_conflict");
  expect(api.saveLuminaBoxMaterialArchive).toHaveBeenCalledWith("f", expect.objectContaining({ overwrite: false }));
});
it("does not reuse a fit with a different material or calibration identity", async () => {
  vi.mocked(api.listLuminaBoxMaterialFits).mockResolvedValue([{ ...fit, reference_id: "other" }, { ...fit, material_symbol: "R" }]);
  await finish();
  expect(api.startLuminaBoxMaterialFit).toHaveBeenCalledOnce();
});

it("retries the same committed archive and fit after its HTTP receipt is lost", async () => {
  vi.mocked(api.saveLuminaBoxMaterialArchive).mockRejectedValueOnce(new Error("Network Error"));
  await expect(finish()).rejects.toThrow("Network Error");
  vi.mocked(api.listLuminaBoxMaterialFits).mockResolvedValue([fit]);
  expect(await finish()).toBe("archived");
  expect(api.startLuminaBoxMaterialFit).toHaveBeenCalledOnce();
  const [first, retry] = vi.mocked(api.saveLuminaBoxMaterialArchive).mock.calls;
  expect(retry).toEqual(first);
  expect(retry[1].overwrite).toBe(false);
});
