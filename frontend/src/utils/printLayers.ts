export const MIN_BACKING_THICKNESS_MM = 0.2;
export const MAX_BACKING_THICKNESS_MM = 10;

export function minBackingThicknessMm(pitch: number): number {
  return Number((Math.ceil(MIN_BACKING_THICKNESS_MM / pitch - 1e-9) * pitch).toFixed(8));
}

export function maxBackingThicknessMm(pitch: number): number {
  return Number((Math.floor(MAX_BACKING_THICKNESS_MM / pitch + 1e-9) * pitch).toFixed(8));
}

// Match the exporter's round-to-even rule, including imported off-grid values.
export function backingThicknessMm(requested: number, pitch: number): number {
  if (requested <= 0) return 0;
  const count = requested / pitch;
  const lower = Math.floor(count);
  const layers = count - lower === 0.5 ? lower + lower % 2 : Math.round(count);
  return Number((Math.max(1, layers) * pitch).toFixed(8));
}

export function clampedBackingThicknessMm(requested: number, pitch: number): number {
  if (requested <= 0) return 0;
  return Math.min(
    maxBackingThicknessMm(pitch),
    Math.max(minBackingThicknessMm(pitch), backingThicknessMm(requested, pitch)),
  );
}

export function effectiveBackingThicknessMm(requested: number, pitch: number): number {
  if (requested <= 0) return 0;
  return requested >= MIN_BACKING_THICKNESS_MM - 1e-9
    ? clampedBackingThicknessMm(requested, pitch)
    : backingThicknessMm(requested, pitch);
}
