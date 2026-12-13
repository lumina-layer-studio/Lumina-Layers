import { getBoxReflectanceWarning, loadBackedGradientDataset } from "./luminaBoxBackedGradient";
import { boxGuideDelay } from "./luminaBoxGuided";
import { BoxProfileWarning, boxRunWarning, isPublishedBacking, saveBoxProfile, type BoxProfileRetry } from "./luminaBoxProfile";
import { listLuminaBoxBackingMaterials, listLuminaBoxMaterialFits, loadLuminaBoxMaterialFit,
  loadLuminaBoxMaterialFitResult, startLuminaBoxMaterialFit, type LuminaBoxMaterialDataset } from "./luminaBoxMaterials";

export type GuideOutcome = "readings" | "awaiting" | "backing" | "archived";

export async function finishGuideProfiles(
  datasetIds: string[], signal: AbortSignal, retry?: BoxProfileRetry, confirmOverwrite: () => boolean = () => false,
): Promise<GuideOutcome> {
  let outcome: GuideOutcome = "readings";
  const start = retry ? datasetIds.indexOf(retry.operation.datasetId) : 0;
  if (start < 0) throw new Error("box_guide_invalid_target");
  const overwrite = () => !signal.aborted && confirmOverwrite();
  for (const id of datasetIds.slice(start)) {
    signal.throwIfAborted();
    const dataset = await loadBackedGradientDataset(id) as LuminaBoxMaterialDataset;
    signal.throwIfAborted();
    const flow = dataset.workflow;
    if (dataset.dataset_id !== id || (flow?.kind !== "material" && flow?.kind !== "backing_material")) {
      throw new Error("box_guide_invalid_target");
    }
    const issue = retry?.operation.datasetId === id ? retry : undefined;
    const tokens = issue?.confirmedTokens ?? undefined;
    if (issue && issue.operation.revision !== dataset.revision) throw new Error("box_guide_invalid_target");
    if (issue?.operation.stage === "archive") {
      if (await saveBoxProfile(issue.operation, overwrite, tokens) === null) throw new Error("box_guide_archive_conflict");
      outcome = "archived";
      continue;
    }
    const history = issue ? [] : await listLuminaBoxMaterialFits(id);
    let fit = history.find(item => item.dataset_revision === dataset.revision && item.fit_mode === flow.kind
      && item.status !== "failed" && (!item.material_symbol || item.material_symbol === flow.material_symbol)
      && (flow.kind === "backing_material" || (!item.capture_reference_id && !item.reference_id)
        || item.capture_reference_id === flow.reference_id || item.reference_id === flow.reference_id
        || (!!flow.backing_id && item.backing_id === flow.backing_id)));
    let result = fit?.status === "complete" ? await loadLuminaBoxMaterialFitResult(fit.fit_id) : undefined;
    if (result?.status === "awaiting_opposite" && flow.kind === "backing_material") {
      const backings = await listLuminaBoxBackingMaterials();
      signal.throwIfAborted();
      if (isPublishedBacking(dataset, backings)) {
        outcome = "backing";
        continue;
      }
    }
    if (result?.status === "not_converged" || result?.status === "awaiting_opposite") { fit = undefined; result = undefined; }
    signal.throwIfAborted();
    if (!fit) {
      try {
        fit = await startLuminaBoxMaterialFit(id, flow.kind === "backing_material" ? "backing_material" : false,
          flow.material_symbol, flow.kind === "material" ? flow.reference_id : "", tokens);
      } catch (cause) {
        const warning = getBoxReflectanceWarning(cause);
        if (warning) throw new BoxProfileWarning(warning, { stage: "fit", datasetId: id, revision: dataset.revision }, tokens);
        throw cause;
      }
    }
    const deadline = Date.now() + 660_000;
    while (fit.status === "queued" || fit.status === "running") {
      if (Date.now() > deadline) throw new Error("box_guide_fit_failed");
      await boxGuideDelay(1500, signal);
      fit = await loadLuminaBoxMaterialFit(fit.fit_id);
    }
    signal.throwIfAborted();
    if (fit.status !== "complete") throw boxRunWarning(fit, id, dataset.revision) ?? new Error("box_guide_fit_failed");
    result ??= await loadLuminaBoxMaterialFitResult(fit.fit_id);
    signal.throwIfAborted();
    if (result.status === "not_converged") throw new Error("box_guide_fit_failed");
    if (result.status === "awaiting_opposite") { outcome = "awaiting"; continue; }
    if (flow.kind === "backing_material") { outcome = "backing"; continue; }
    const metadata = { name: dataset.name, brand: dataset.brand, material_type: dataset.material_type, notes: dataset.notes };
    if (await saveBoxProfile({ stage: "archive", datasetId: id, revision: dataset.revision, fitId: fit.fit_id, metadata }, overwrite) === null) {
      throw new Error("box_guide_archive_conflict");
    }
    outcome = "archived";
  }
  return outcome;
}
