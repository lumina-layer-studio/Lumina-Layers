import { getBoxReflectanceWarning, type BoxReflectanceWarning } from "./luminaBoxBackedGradient";
import {
  saveLuminaBoxMaterialArchive, type BoxArchiveMetadata, type LuminaBoxBackingMaterial,
  type LuminaBoxMaterialDataset, type LuminaBoxMaterialFitRun,
} from "./luminaBoxMaterials";

type ProfileOperation = { datasetId: string; revision: number } & (
  | { stage: "fit"; fitId?: string }
  | { stage: "archive"; fitId: string; metadata: BoxArchiveMetadata }
);

/** Keep the warning with the exact operation that may be repeated. */
export class BoxProfileWarning extends Error {
  readonly confirmedTokens: string[] | null;
  readonly warning: BoxReflectanceWarning;
  readonly operation: ProfileOperation;

  constructor(warning: BoxReflectanceWarning, operation: ProfileOperation, previous: string[] = []) {
    super(warning.code);
    this.warning = warning;
    this.operation = operation;
    const token = warning.code === "box_bare_white_above_reference" && warning.confirmation_token;
    this.confirmedTokens = token ? [...new Set([...previous, token])] : null;
  }
}

export type BoxProfileRetry = Pick<BoxProfileWarning, "operation" | "confirmedTokens">;

export function isPublishedBacking(dataset: LuminaBoxMaterialDataset, backings: LuminaBoxBackingMaterial[]) {
  const flow = dataset.workflow;
  return flow?.kind === "backing_material" && backings.some(item => item.status === "ready"
    && item.material_id === flow.backing_material_id && item.dataset_id === dataset.dataset_id
    && item.dataset_revision === dataset.revision);
}

export function boxRunWarning(run: LuminaBoxMaterialFitRun, datasetId: string, revision: number) {
  if (run.status !== "failed" || run.dataset_revision !== revision || (run.dataset_id && run.dataset_id !== datasetId)) return null;
  const warning = getBoxReflectanceWarning(run);
  return warning ? new BoxProfileWarning(warning, { stage: "fit", datasetId, revision, fitId: run.fit_id }, run.white_confirmations) : null;
}

export async function saveBoxProfile(
  operation: Extract<ProfileOperation, { stage: "archive" }>,
  confirmOverwrite: () => boolean, tokens?: string[],
) {
  const payload = { ...operation.metadata, ...(tokens?.length ? { white_confirmations: tokens } : {}) };
  let overwrite = false;
  for (;;) {
    try {
      return await saveLuminaBoxMaterialArchive(operation.fitId, { ...payload, overwrite });
    } catch (cause) {
      const warning = getBoxReflectanceWarning(cause);
      if (warning) throw new BoxProfileWarning(warning, operation, tokens);
      if (overwrite || (cause as { response?: { status?: number } } | null)?.response?.status !== 409) throw cause;
      if (!confirmOverwrite()) return null;
      overwrite = true;
    }
  }
}
