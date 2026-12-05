import { BACKED_GRADIENT_THICKNESSES, type BackedGradientDataset } from "./luminaBoxBackedGradient";
import type { LuminaBoxMaterialDataset } from "./luminaBoxMaterials";
import type { BoxXYZ } from "./luminaBoxMotion";
import { backedGradientSlotKey, type BackedGradientTarget } from "../utils/luminaBoxBackedGradientCapture";

export interface BoxGuideStep {
  datasetId: string;
  name: string;
  target: BackedGradientTarget;
  thickness: number;
  patchIndex: number;
}

export interface GuideSession {
  captureId: string;
  steps: BoxGuideStep[];
  index: number;
  lastCard?: string;
  lastReflection?: BoxXYZ;
  datasetIds?: string[];
}

export function boxGuideCardKey(step: BoxGuideStep): string {
  return `${step.datasetId}:${step.target.sample_role}:${step.target.backing}`;
}

/** A new pair is the only operation that passes two explicitly identified datasets. */
export function buildBoxGuideSteps(members: LuminaBoxMaterialDataset[], remeasure: boolean): BoxGuideStep[] {
  return members.flatMap((member) => {
    const flow = member.workflow;
    if (flow?.kind !== "material" && flow?.kind !== "backing_material") return [];
    const symbol = flow.material_symbol;
    const backings = flow.kind === "backing_material" ? [symbol === "W" ? "K" as const : "W" as const]
      : ["K", "W"] as const;
    const steps: BoxGuideStep[] = backings.flatMap((backing) => BACKED_GRADIENT_THICKNESSES.map((thickness, patchIndex) => ({
      datasetId: member.dataset_id, name: member.name,
      target: { material_symbol: symbol, backing, sample_role: "coated" as const }, thickness, patchIndex,
    })));
    if (flow.kind === "backing_material") {
      steps.push({ datasetId: member.dataset_id, name: member.name,
        target: { material_symbol: symbol, backing: flow.material_symbol, sample_role: "bare_backing" }, thickness: 0, patchIndex: -1 });
    }
    return remeasure ? steps : steps.filter((step) => !member.selected_capture_ids[backedGradientSlotKey(step.target, step.thickness)]);
  });
}

export function isBoxGuideStepCurrent(step: BoxGuideStep, dataset: BackedGradientDataset): boolean {
  if (step.datasetId !== dataset.dataset_id) return false;
  return buildBoxGuideSteps([dataset as LuminaBoxMaterialDataset], true).some((candidate) =>
    candidate.patchIndex === step.patchIndex
    && backedGradientSlotKey(candidate.target, candidate.thickness) === backedGradientSlotKey(step.target, step.thickness));
}
