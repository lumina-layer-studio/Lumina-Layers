import { ColorMode, StructureMode } from "../api/types";

export type PlateZFace = "up" | "down" | "double";

export function resolvePlateZFace(options: {
  colorMode: string;
  structureMode: string;
}): PlateZFace {
  if (options.colorMode.includes("5-Color Extended") || options.colorMode === ColorMode.FIVE_COLOR_EXT) {
    return "up";
  }
  if (
    options.structureMode === StructureMode.DOUBLE_SIDED ||
    options.structureMode === "Double-sided" ||
    options.structureMode === "双面"
  ) {
    return "double";
  }
  return "down";
}

function toPositiveMicrometres(valueMm: number): number | null {
  if (!Number.isFinite(valueMm) || valueMm <= 0) return null;
  const um = Math.round(valueMm * 1000);
  if (um <= 0 || Math.abs(um - valueMm * 1000) > 1e-3) return null;
  return um;
}

function appendConstantSteps(boundaries: number[], totalUm: number, stepUm: number): void {
  let remaining = totalUm;
  let cursor = boundaries[boundaries.length - 1] ?? 0;
  while (remaining > 0) {
    const delta = remaining > stepUm ? stepUm : remaining;
    cursor += delta;
    boundaries.push(cursor);
    remaining -= delta;
  }
}

export function buildFlatPlateZBoundariesUm(options: {
  opticalLayers: number;
  opticalLayerHeightMm: number;
  backingThicknessMm: number;
  backingStepMm?: number;
  face: PlateZFace;
}): number[] {
  const opticalLayers = Math.max(1, Math.round(options.opticalLayers));
  const opticalStepUm = toPositiveMicrometres(options.opticalLayerHeightMm) ?? 80;
  const backingTotalUm = toPositiveMicrometres(options.backingThicknessMm) ?? 600;
  const backingStepUm = toPositiveMicrometres(options.backingStepMm ?? 0.2) ?? 200;

  const boundaries = [0];
  if (options.face === "up") {
    appendConstantSteps(boundaries, backingTotalUm, backingStepUm);
    appendConstantSteps(boundaries, opticalLayers * opticalStepUm, opticalStepUm);
    return boundaries;
  }
  if (options.face === "double") {
    appendConstantSteps(boundaries, opticalLayers * opticalStepUm, opticalStepUm);
    appendConstantSteps(boundaries, backingTotalUm, backingStepUm);
    appendConstantSteps(boundaries, opticalLayers * opticalStepUm, opticalStepUm);
    return boundaries;
  }
  appendConstantSteps(boundaries, opticalLayers * opticalStepUm, opticalStepUm);
  appendConstantSteps(boundaries, backingTotalUm, backingStepUm);
  return boundaries;
}

export function parsePlateZBoundariesText(raw: string): {
  boundaries: number[] | null;
  error: string | null;
} {
  const tokens = raw
    .split(/[\s,;]+/)
    .map((token) => token.trim())
    .filter((token) => token.length > 0);
  if (tokens.length === 0) {
    return { boundaries: [], error: null };
  }
  const parsed: number[] = [];
  for (const token of tokens) {
    if (!/^\d+$/.test(token)) {
      return { boundaries: null, error: "Each Z boundary must be a non-negative integer in µm." };
    }
    const value = Number(token);
    if (!Number.isSafeInteger(value) || value < 0) {
      return { boundaries: null, error: "Z boundary must be a safe integer in µm." };
    }
    parsed.push(value);
  }
  if (parsed.length < 2) {
    return { boundaries: null, error: "At least two Z boundaries are required." };
  }
  if (parsed[0] !== 0) {
    return { boundaries: null, error: "First Z boundary must be 0 µm." };
  }
  for (let i = 1; i < parsed.length; i += 1) {
    if (parsed[i] <= parsed[i - 1]) {
      return { boundaries: null, error: "Z boundaries must strictly increase." };
    }
  }
  return { boundaries: parsed, error: null };
}

export function validateFlatPlateZBoundaries(options: {
  boundariesUm: number[];
  opticalLayers: number;
  opticalLayerHeightMm: number;
  backingThicknessMm: number;
  face: PlateZFace;
}): string | null {
  const edges = options.boundariesUm;
  if (edges.length === 0) return null;
  if (edges.length < 2 || edges[0] !== 0) {
    return "Plate Z boundaries must start at 0 µm and contain at least 2 entries.";
  }
  for (let i = 1; i < edges.length; i += 1) {
    if (!Number.isSafeInteger(edges[i]) || edges[i] <= edges[i - 1]) {
      return "Plate Z boundaries must strictly increase as integer micrometres.";
    }
  }
  const opticalHeightUm = toPositiveMicrometres(options.opticalLayerHeightMm);
  const backingHeightUm = toPositiveMicrometres(options.backingThicknessMm);
  if (opticalHeightUm === null || backingHeightUm === null) {
    return "Optical layer height and backing thickness must be representable in integer µm.";
  }
  const count = edges.length - 1;
  const backingStart = options.face === "up" ? 0 : options.opticalLayers;
  const backingEnd = options.face === "down" ? count : count - options.opticalLayers;
  if (backingStart >= backingEnd) {
    return "Not enough Z layers for the configured optical layers and backing board.";
  }
  if (edges[backingEnd] - edges[backingStart] !== backingHeightUm) {
    return `Backing segment sum (${((edges[backingEnd] - edges[backingStart]) / 1000).toFixed(2)} mm) does not match backing thickness (${(backingHeightUm / 1000).toFixed(2)} mm).`;
  }
  for (let i = 0; i < count; i += 1) {
    if (i >= backingStart && i < backingEnd) continue;
    if (edges[i + 1] - edges[i] !== opticalHeightUm) {
      return `Optical layer ${i + 1} (${edges[i + 1] - edges[i]} µm) conflicts with calibrated height (${opticalHeightUm} µm).`;
    }
  }
  return null;
}
