import { workshopV3Registry } from "./registry";
import type {
  WorkflowGenerationPlan,
  WorkflowSnapshot,
  WorkshopFormSelection,
} from "./workflowTypes";

export interface ConverterWorkflowStateView {
  imageFile: File | null;
  target_width_mm: number;
  target_height_mm: number;
  face_orientation: "down" | "up";
  layer_height_mm: number;
  workshopForm: WorkshopFormSelection | null;
  palette?: Array<{ id?: string; hex?: string; name?: string }>;
}

export type WorkshopFormExportGuardResult =
  | { allowed: true; missingPlugin: false }
  | {
      allowed: false;
      missingPlugin: true;
      formId: string;
      providerId: string;
      providerVersion: string;
      message: string;
    };

/**
 * Prevent silent flat export when a project references a Workshop v3 creative form
 * whose exact plugin/provider, version, or parameter schema is currently missing or disabled.
 * User must either re-enable/install the matching plugin OR explicitly duplicate/convert to a flat base project.
 */
export function evaluateWorkshopFormExportGuard(
  activeForm: WorkshopFormSelection | null,
): WorkshopFormExportGuardResult {
  if (!activeForm) {
    return { allowed: true, missingPlugin: false };
  }
  const provider = workshopV3Registry.getMatchingProvider(activeForm);
  if (!provider) {
    return {
      allowed: false,
      missingPlugin: true,
      formId: activeForm.formId,
      providerId: activeForm.providerId,
      providerVersion: activeForm.providerVersion,
      message: `Creative form "${activeForm.formId}" requires provider "${activeForm.providerId}@${activeForm.providerVersion}" (schema v${activeForm.schemaVersion}). Re-enable the plugin or duplicate as a flat project before exporting.`,
    };
  }
  return { allowed: true, missingPlugin: false };
}

export function buildWorkflowSnapshotFromConverter(
  state: ConverterWorkflowStateView,
  revision: number,
  options: {
    opticalModelVersion?: string;
    printerBedMm?: { width: number; height: number };
  } = {},
): WorkflowSnapshot {
  const isSvg = Boolean(
    state.imageFile
    && (state.imageFile.type === "image/svg+xml" || /\.svg$/i.test(state.imageFile.name)),
  );
  const sourceKind: WorkflowSnapshot["sourceKind"] = !state.imageFile
    ? "none"
    : isSvg
      ? "svg"
      : "raster";

  const paletteSlots = (state.palette ?? []).map((entry, idx) => ({
    slotIndex: idx,
    materialId: entry.id || `material-slot-${idx}`,
    name: entry.name || `Slot ${idx + 1}`,
    hexColor: entry.hex || "",
  }));

  return Object.freeze({
    revision,
    hasImage: Boolean(state.imageFile),
    sourceKind,
    targetWidthMm: Number.isFinite(state.target_width_mm) ? state.target_width_mm : 100,
    targetHeightMm: Number.isFinite(state.target_height_mm) ? state.target_height_mm : 100,
    faceOrientation: state.face_orientation === "up" ? "up" : "down",
    layerHeightMm: Number.isFinite(state.layer_height_mm) ? state.layer_height_mm : 0.08,
    paletteSlots: Object.freeze(paletteSlots),
    opticalModelVersion: options.opticalModelVersion ?? "kubelka-munk-two-flux-v1",
    printerBedMm: Object.freeze(options.printerBedMm ?? { width: 256, height: 256 }),
    activeForm: state.workshopForm ? structuredClone(state.workshopForm) : null,
  });
}

export async function generateActiveFormPlan(
  snapshot: WorkflowSnapshot,
  signal: AbortSignal,
): Promise<WorkflowGenerationPlan | null> {
  const activeForm = snapshot.activeForm;
  if (!activeForm) return null;
  const guard = evaluateWorkshopFormExportGuard(activeForm);
  if (!guard.allowed) {
    throw new Error(guard.message);
  }
  const registered = workshopV3Registry.getMatchingProvider(activeForm);
  if (!registered) {
    throw new Error(
      `No matching provider for form "${activeForm.formId}" (${activeForm.providerId}@${activeForm.providerVersion})`,
    );
  }
  const plan = await registered.provider.generatePlan(snapshot, activeForm.params, signal);
  if (
    plan.formId !== activeForm.formId
    || plan.providerId !== activeForm.providerId
    || plan.providerVersion !== activeForm.providerVersion
    || plan.sourceRevision !== snapshot.revision
  ) {
    throw new Error(
      `Generated form plan metadata mismatch for "${activeForm.formId}" at revision ${snapshot.revision}`,
    );
  }
  return plan;
}
