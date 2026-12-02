import { loadBackedGradientDataset } from "./luminaBoxBackedGradient";
import { boxGuideDelay } from "./luminaBoxGuided";
import { listLuminaBoxMaterialFits, loadLuminaBoxMaterialFit, loadLuminaBoxMaterialFitResult,
  saveLuminaBoxMaterialArchive, startLuminaBoxMaterialFit, type LuminaBoxMaterialDataset } from "./luminaBoxMaterials";

export type GuideOutcome = "readings" | "awaiting" | "backing" | "archived";

export async function finishGuideProfiles(datasetIds: string[], signal: AbortSignal): Promise<GuideOutcome> {
  let outcome: GuideOutcome = "readings";
  for (const id of datasetIds) {
    signal.throwIfAborted();
    const dataset = await loadBackedGradientDataset(id) as LuminaBoxMaterialDataset;
    const flow = dataset.workflow;
    if (flow?.kind !== "material" && flow?.kind !== "backing_material") throw new Error("box_guide_invalid_target");
    const history = await listLuminaBoxMaterialFits(id);
    const candidate = history.find(item => item.dataset_revision === dataset.revision && item.fit_mode === flow.kind
      && item.status !== "failed" && (!item.material_symbol || item.material_symbol === flow.material_symbol)
      && (flow.kind === "backing_material" || (!item.capture_reference_id && !item.reference_id)
        || item.capture_reference_id === flow.reference_id || item.reference_id === flow.reference_id
        || (!!flow.backing_id && item.backing_id === flow.backing_id)));
    let fit = candidate;
    let result = fit?.status === "complete" ? await loadLuminaBoxMaterialFitResult(fit.fit_id) : undefined;
    if (result?.status === "not_converged" || result?.status === "awaiting_opposite") { fit = undefined; result = undefined; }
    signal.throwIfAborted();
    fit ??= await startLuminaBoxMaterialFit(id, flow.kind === "backing_material" ? "backing_material" : false,
      flow.material_symbol, flow.kind === "material" ? flow.reference_id : "");
    const deadline = Date.now() + 660_000;
    while (fit.status === "queued" || fit.status === "running") {
      if (Date.now() > deadline) throw new Error("box_guide_fit_failed");
      await boxGuideDelay(1500, signal);
      fit = await loadLuminaBoxMaterialFit(fit.fit_id);
    }
    signal.throwIfAborted();
    if (fit.status !== "complete") throw new Error("box_guide_fit_failed");
    result ??= await loadLuminaBoxMaterialFitResult(fit.fit_id);
    signal.throwIfAborted();
    if (result.status === "not_converged") throw new Error("box_guide_fit_failed");
    if (result.status === "awaiting_opposite") { outcome = "awaiting"; continue; }
    if (flow.kind === "backing_material") { outcome = "backing"; continue; }
    try {
      await saveLuminaBoxMaterialArchive(fit.fit_id, { name: dataset.name, brand: dataset.brand,
        material_type: dataset.material_type, notes: dataset.notes, overwrite: false });
      outcome = "archived";
    } catch (cause) {
      if ((cause as { response?: { status?: number } }).response?.status === 409) throw new Error("box_guide_archive_conflict");
      throw cause;
    }
  }
  return outcome;
}
