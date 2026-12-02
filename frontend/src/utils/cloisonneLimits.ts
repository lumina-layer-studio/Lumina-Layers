function parseNozzleMm(nozzleSize: string): number {
  const cleaned = nozzleSize.trim().toLowerCase().replace(/mm$/, "");
  const parsed = Number.parseFloat(cleaned);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 0.4;
}

/**
 * Mirrors backend `config.cloisonne_wire_width_limits`:
 * nominal wall width = max(requested, 1.125 * nozzle), max allowed = 2.2 * requested.
 * Returns the minimum slider-valid wire width (rounded up to 0.04 mm steps) when the
 * current setting would be rejected, or null when valid.
 */
export function getCloisonneMinWireWidthMm(
  wireWidthMm: number,
  nozzleSize: string,
): { nozzleMm: number; minRequiredMm: number } | null {
  const nozzleMm = parseNozzleMm(nozzleSize);
  const minNominalWall = 1.125 * nozzleMm;
  const maxLocalLimit = 2.2 * wireWidthMm;
  if (minNominalWall <= maxLocalLimit + 1e-9) {
    return null;
  }
  const exactMin = minNominalWall / 2.2;
  const minRequiredMm = Math.min(1.2, Math.ceil(exactMin * 25 - 1e-9) / 25);
  return { nozzleMm, minRequiredMm };
}
