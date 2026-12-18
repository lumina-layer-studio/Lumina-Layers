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

export const COATING_STEPPED_ROOF_ALIGNMENT_WARNING_PREFIX =
  "coating_stepped_roof_alignment_conflict";

export function formatCoatingAlignmentWarning(
  warning: string,
  t: (key: string) => string,
): string | null {
  if (!warning.startsWith(COATING_STEPPED_ROOF_ALIGNMENT_WARNING_PREFIX)) {
    return null;
  }
  const rest = warning.slice(COATING_STEPPED_ROOF_ALIGNMENT_WARNING_PREFIX.length);
  const fields: Record<string, string> = {};
  if (rest.startsWith(":")) {
    for (const token of rest.slice(1).split(";")) {
      const eq = token.indexOf("=");
      if (eq > 0) {
        fields[token.slice(0, eq)] = token.slice(eq + 1);
      }
    }
  }
  const target = fields.target ? `${fields.target} mm` : "";
  const deviation = fields.deviation
    ? fields.deviation
        .split(",")
        .filter(Boolean)
        .map((v) => `${v} mm`)
        .join(" / ")
    : "";
  const recommended = fields.recommended
    ? fields.recommended
        .split(",")
        .filter(Boolean)
        .map((v) => `${v} mm`)
        .join(" / ")
    : "";
  if (target && deviation && recommended) {
    return t("coating_stepped_roof_alignment_warning_with_recommendations")
      .replace("{target}", target)
      .replace("{deviation}", deviation)
      .replace("{recommended}", recommended);
  }
  if (target && deviation) {
    return t("coating_stepped_roof_alignment_warning_no_recommendations")
      .replace("{target}", target)
      .replace("{deviation}", deviation);
  }
  return t("coating_stepped_roof_alignment_warning_generic");
}
