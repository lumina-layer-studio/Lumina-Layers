import { BACKED_GRADIENT_THICKNESSES } from "../api/luminaBoxBackedGradient";
import { boxGuideCardKey, buildBoxGuideSteps, type BoxGuideStep, type GuideSession } from "../api/luminaBoxGuidePlan";
import type { LuminaBoxMaterialDataset } from "../api/luminaBoxMaterials";
import type { BoxMaterialDraft } from "../hooks/useLuminaBoxMaterialSetup";
import { backedGradientSlotKey } from "./luminaBoxBackedGradientCapture";

type Translate = (key: string) => string;
/** Convert CIE 1931 percent XYZ (0..100+) into clamped CSS sRGB for live swatches and 3D preview cards. */
export function xyzPercentToSrgb(xyz: readonly [number, number, number]): string {
  const x = Math.max(0, xyz[0]) / 100;
  const y = Math.max(0, xyz[1]) / 100;
  const z = Math.max(0, xyz[2]) / 100;
  const lin = [
    3.2406 * x - 1.5372 * y - 0.4986 * z,
    -0.9689 * x + 1.8758 * y + 0.0415 * z,
    0.0557 * x - 0.2040 * y + 1.0570 * z,
  ];
  const rgb = lin.map((c) => {
    const clamped = Math.max(0, Math.min(1, c));
    const gamma = clamped <= 0.0031308 ? 12.92 * clamped : 1.055 * Math.pow(clamped, 1 / 2.4) - 0.055;
    return Math.round(Math.max(0, Math.min(1, gamma)) * 255);
  });
  return `rgb(${rgb[0]}, ${rgb[1]}, ${rgb[2]})`;
}

export const interpolate = (text: string, values: Record<string, string | number>) =>
  text.replace(/\{(\w+)\}/g, (match, key: string) => String(values[key] ?? match));

export const cardName = (step: BoxGuideStep, t: Translate) => `${step.name} · ${t(step.target.sample_role === "bare_backing"
  ? "box_guide_bare" : step.target.backing === "K" ? "box_guide_card_black" : "box_guide_card_white")}`;

function track(cardKey: string, title: string, isBare: boolean, isCurrentCard: boolean,
  slots: { patchIndex: number; thicknessLabel: string; saved: boolean; current: boolean }[]) {
  const savedCount = slots.filter(slot => slot.saved).length;
  return { cardKey, title, isBare, isCurrentCard, slots, savedCount, totalCount: slots.length, isComplete: savedCount === slots.length };
}
export type CardTrackData = ReturnType<typeof track>;

export function previewTracks(mode: "material" | "backings", draft: BoxMaterialDraft, t: Translate) {
  const result: CardTrackData[] = [];
  for (const backing of ["K", "W"] as const) {
    const material = mode === "material" ? draft.name.trim() : backing === "K"
      ? draft.whiteName.trim() || t("lumina_box_white_material") : draft.blackName.trim() || t("lumina_box_black_material");
    const title = t(backing === "K" ? "box_guide_card_black" : "box_guide_card_white");
    result.push(track(backing, material ? `${material} · ${title}` : title, false, false,
      BACKED_GRADIENT_THICKNESSES.map((mm, patchIndex) => ({ patchIndex, thicknessLabel: mm.toFixed(2), saved: false, current: false }))));
    if (mode === "backings") result.push(track(backing + "-bare", `${material} · ${t("box_guide_bare")}`, true, false,
      [{ patchIndex: -1, thicknessLabel: "3.00", saved: false, current: false }]));
  }
  return result;
}

export function captureTracks(datasets: LuminaBoxMaterialDataset[], run: GuideSession | null, step: BoxGuideStep | undefined,
  t: Translate, completedIds: string[] = []) {
  const ids = run?.datasetIds ?? (run ? [...new Set(run.steps.map(item => item.datasetId))] : completedIds);
  const fullPlan = ids.flatMap(id => {
    const dataset = datasets.find(item => item.dataset_id === id);
    return dataset ? buildBoxGuideSteps([dataset], true) : run?.steps.filter(item => item.datasetId === id) ?? [];
  });
  const groups = new Map<string, BoxGuideStep[]>();
  for (const item of fullPlan) {
    const key = boxGuideCardKey(item);
    const group = groups.get(key);
    if (group) group.push(item); else groups.set(key, [item]);
  }
  return [...groups].map(([key, items]) => {
    const first = items[0];
    const dataset = datasets.find(item => item.dataset_id === first.datasetId);
    const isCurrent = !!(run && step && run.index < run.steps.length && boxGuideCardKey(step) === key);
    return track(key, cardName(first, t), first.patchIndex < 0, isCurrent, items.map(item => {
      const index = run?.steps.findIndex(s => boxGuideCardKey(s) === key && s.patchIndex === item.patchIndex) ?? -1;
      return { patchIndex: item.patchIndex, thicknessLabel: item.patchIndex < 0 ? "3.00" : item.thickness.toFixed(2),
        saved: run && index >= 0 ? index < run.index : !!dataset?.selected_capture_ids[backedGradientSlotKey(item.target, item.thickness)],
        current: isCurrent && item.patchIndex === step?.patchIndex };
    }));
  });
}
