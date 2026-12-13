import { beforeEach, expect, it, vi } from "vitest";
import { finishGuideProfiles } from "../api/luminaBoxGuideFit";
import { loadBackedGradientDataset } from "../api/luminaBoxBackedGradient";
import * as api from "../api/luminaBoxMaterials";
vi.mock("../api/luminaBoxBackedGradient", async (original) => ({
  ...await original<typeof import("../api/luminaBoxBackedGradient")>(), loadBackedGradientDataset: vi.fn(),
}));
vi.mock("../api/luminaBoxMaterials", () => ({
  listLuminaBoxBackingMaterials: vi.fn(), listLuminaBoxMaterialFits: vi.fn(), loadLuminaBoxMaterialFit: vi.fn(), loadLuminaBoxMaterialFitResult: vi.fn(),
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

const token = "a".repeat(64);
const bright = { code: "box_bare_white_above_reference", reflectance_percent_xyz: [122.9, 122.78, 132.41], confirmation_token: token } as const;
const warning = { response: { status: 422, data: { detail: bright } } };
const backing = { ...dataset, workflow: { kind: "backing_material", material_symbol: "W", backing_material_id: "white",
  opposite_material_id: "black" } } as api.LuminaBoxMaterialDataset;

it("retries only the frozen historical archive, retaining the overwrite decision and bypassing newer candidates", async () => {
  vi.mocked(api.listLuminaBoxMaterialFits).mockResolvedValue([fit]);
  vi.mocked(api.saveLuminaBoxMaterialArchive).mockRejectedValueOnce(warning).mockRejectedValueOnce({ response: { status: 409 } });
  const issue = await finish().catch(error => error);
  expect(issue.operation).toMatchObject({ stage: "archive", datasetId: "d", revision: 1, fitId: "f" });
  vi.mocked(api.listLuminaBoxMaterialFits).mockResolvedValue([{ ...fit, fit_id: "replacement" }]);
  const overwrite = vi.fn(() => true);
  expect(await finishGuideProfiles(["d"], new AbortController().signal, issue, overwrite)).toBe("archived");
  expect(api.startLuminaBoxMaterialFit).not.toHaveBeenCalled();
  expect(api.listLuminaBoxMaterialFits).toHaveBeenCalledOnce();
  expect(overwrite).toHaveBeenCalledOnce();
  expect(api.saveLuminaBoxMaterialArchive).toHaveBeenLastCalledWith("f", expect.objectContaining({
    white_confirmations: [token], overwrite: true, name: "Blue",
  }));
});

it("confirms only the failed member of a pair and never carries a token into a later dataset", async () => {
  vi.mocked(loadBackedGradientDataset).mockImplementation(async id => ({ ...backing, dataset_id: id }));
  vi.mocked(api.startLuminaBoxMaterialFit).mockResolvedValueOnce(fit).mockRejectedValueOnce(warning);
  const ids = ["before", "target", "after"];
  const issue = await finishGuideProfiles(ids, new AbortController().signal).catch(error => error);
  expect(issue.operation).toMatchObject({ stage: "fit", datasetId: "target", revision: 1 });
  expect(await finishGuideProfiles(ids, new AbortController().signal, issue)).toBe("backing");
  expect(vi.mocked(api.startLuminaBoxMaterialFit).mock.calls.map(call => [call[0], call[4]])).toEqual([
    ["before", undefined], ["target", undefined], ["target", [token]], ["after", undefined],
  ]);
});

it("rejects stale confirmation after remeasurement", async () => {
  vi.mocked(api.startLuminaBoxMaterialFit).mockRejectedValueOnce(warning);
  const issue = await finish().catch(error => error);
  vi.mocked(loadBackedGradientDataset).mockResolvedValue({ ...dataset, revision: 2 });
  await expect(finishGuideProfiles(["d"], new AbortController().signal, issue)).rejects.toThrow("box_guide_invalid_target");
  expect(api.startLuminaBoxMaterialFit).toHaveBeenCalledOnce();
});

it.each([1, 2])("reuses an awaiting backing only when the published revision matches (%s)", async revision => {
  vi.mocked(loadBackedGradientDataset).mockResolvedValue(backing);
  vi.mocked(api.listLuminaBoxMaterialFits).mockResolvedValue([{ ...fit, fit_mode: "backing_material" }]);
  vi.mocked(api.loadLuminaBoxMaterialFitResult).mockResolvedValueOnce({ status: "awaiting_opposite" });
  vi.mocked(api.listLuminaBoxBackingMaterials).mockResolvedValue([{
    material_id: "white", name: "White", dataset_id: "d", dataset_revision: revision, role: "W", status: "ready",
  }]);
  expect(await finish()).toBe("backing");
  expect(api.startLuminaBoxMaterialFit).toHaveBeenCalledTimes(revision === 1 ? 0 : 1);
});

it("propagates an asynchronous group failure with no override for a coated reading", async () => {
  vi.mocked(api.startLuminaBoxMaterialFit).mockResolvedValue({ ...fit, status: "failed",
    reflectance_warning: { code: "box_reflectance_out_of_range", reflectance_percent_xyz: [111, 98, 97] } });
  const issue = await finish().catch(error => error);
  expect(issue.operation).toMatchObject({ stage: "fit", datasetId: "d", fitId: "f" });
  expect(issue.warning.reflectance_percent_xyz).toEqual([111, 98, 97]);
  expect(issue.confirmedTokens).toBeNull();
});

it("keeps a plain archive retry on the same historical fit without implicitly confirming it", async () => {
  vi.mocked(api.listLuminaBoxMaterialFits).mockResolvedValue([fit]);
  vi.mocked(api.saveLuminaBoxMaterialArchive).mockRejectedValue(warning);
  const issue = await finish().catch(error => error);
  vi.mocked(api.listLuminaBoxMaterialFits).mockResolvedValue([]);
  await expect(finishGuideProfiles(["d"], new AbortController().signal, { operation: issue.operation, confirmedTokens: null }))
    .rejects.toMatchObject({ operation: issue.operation });
  expect(api.startLuminaBoxMaterialFit).not.toHaveBeenCalled();
  expect(vi.mocked(api.saveLuminaBoxMaterialArchive).mock.calls[1]).toEqual(vi.mocked(api.saveLuminaBoxMaterialArchive).mock.calls[0]);
});
