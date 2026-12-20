// Match the exporter's round-to-even rule, including imported off-grid values.
export function backingThicknessMm(requested: number, pitch: number): number {
  if (requested === 0) return 0;
  const count = requested / pitch;
  const lower = Math.floor(count);
  const layers = count - lower === 0.5 ? lower + lower % 2 : Math.round(count);
  return Number((Math.max(1, layers) * pitch).toFixed(8));
}
