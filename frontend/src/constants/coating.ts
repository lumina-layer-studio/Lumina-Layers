/** Shared transparent coating thickness bounds and quantization (mm). */
export const MIN_COATING_HEIGHT_MM = 0.04;
export const MAX_COATING_HEIGHT_MM = 0.2;
export const COATING_HEIGHT_STEP_MM = 0.02;
export const DEFAULT_COATING_HEIGHT_MM = 0.08;

/**
 * Snap a coating thickness to the 0.02 mm physical grid (half-up), matching
 * backend `core.print_layers.resolve_coating_height_mm`.
 */
export function normalizeCoatingHeightMm(
  value: number,
  fallback = DEFAULT_COATING_HEIGHT_MM,
): number {
  const height = Number.isFinite(value) && value > 0 ? value : fallback;
  const clamped = Math.min(MAX_COATING_HEIGHT_MM, Math.max(MIN_COATING_HEIGHT_MM, height));
  const ticks = Math.floor(clamped / COATING_HEIGHT_STEP_MM + 0.5);
  return Math.round(ticks * COATING_HEIGHT_STEP_MM * 1_000_000) / 1_000_000;
}
