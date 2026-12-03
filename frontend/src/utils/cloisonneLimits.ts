import type { CloisonneEnamelMode, CloisonneFillMode, CloisonneWireProfile, CloisonneWireSource } from "../api/types";

function parseNozzleMm(size: string | number): number {
  const parsed = typeof size === "number" ? size : Number(size.trim().toLowerCase().replace(/mm$/, "").trim());
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 0.4;
}

const roundUpWidth = (value: number) => Math.ceil(value * 50 - 1e-9) / 50;
const snapLayers = (layers: number, step: number) => Number((layers * step).toFixed(6));

export function getCloisonneMinWireWidthMm(wireWidthMm: number, nozzleSize: string) {
  const nozzleMm = parseNozzleMm(nozzleSize);
  const minimum = 1.125 * nozzleMm / 2.2;
  return wireWidthMm + 1e-9 < minimum
    ? { nozzleMm, minRequiredMm: Math.max(0.2, roundUpWidth(minimum)) }
    : null;
}

interface ProcessContext {
  nozzleSize: string | number;
  layerHeightMm: number;
  slicer: string;
  wireSource: CloisonneWireSource;
  fillMode: CloisonneFillMode;
  enamelMode: CloisonneEnamelMode;
  wireProfile: CloisonneWireProfile;
  wireHeightMm: number;
}

export function cloisonneProcess(ctx: ProcessContext) {
  const nozzleMm = parseNozzleMm(ctx.nozzleSize);
  const heightStepMm = Number.isFinite(ctx.layerHeightMm) && ctx.layerHeightMm > 0 ? ctx.layerHeightMm : 0.08;
  const classic = ctx.slicer === "BambuStudio" && (
    (ctx.fillMode === "empty" && (ctx.wireSource === "lineart" || ctx.wireSource === "custom")) ||
    (ctx.fillMode === "printed" && ctx.wireSource === "custom" && ctx.enamelMode === "flat")
  );
  const minPrintableWallMm = 1.125 * nozzleMm;
  const minWireWidthMm = Math.max(0.2, roundUpWidth(minPrintableWallMm / 2.2));
  const bevelThresholdMm = Number(((ctx.wireSource === "structural" ? 1.55 : 1.30) * nozzleMm).toFixed(6));
  const outerWallMm = nozzleMm <= 0.25 ? 0.22 : 0.42;
  const width = ctx.wireProfile === "bevel"
    ? Math.round((bevelThresholdMm + Math.min(0.12, Math.max(0.08, 0.30 * nozzleMm))) * 50 + 1e-9) / 50
    : roundUpWidth(Math.max(0.24, minPrintableWallMm, classic ? outerWallMm : 0));
  const minLayers = Math.max(1, Math.ceil(0.04 / heightStepMm - 1e-9));
  const maxLayers = Math.floor(1 / heightStepMm + 1e-9);
  const targetLayers = Math.round((ctx.fillMode === "printed" ? 0.40 : 0.80) / heightStepMm);
  return {
    nozzleMm, wallGenerator: classic ? "classic" : "arachne", minWireWidthMm, minPrintableWallMm, bevelThresholdMm,
    recommendedWireWidthMm: Math.min(1.20, Math.max(0.20, width)),
    heightStepMm, minWireHeightMm: snapLayers(minLayers, heightStepMm), maxWireHeightMm: snapLayers(maxLayers, heightStepMm),
    recommendedWireHeightMm: snapLayers(Math.max(minLayers, Math.min(maxLayers, targetLayers)), heightStepMm),
    wireHeightLayers: Math.max(1, Math.round(ctx.wireHeightMm / heightStepMm)),
  };
}
