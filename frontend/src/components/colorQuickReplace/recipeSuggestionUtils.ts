/**
 * Shared helpers for rendering quick-recolor recipe suggestions.
 * 快速换色中配方推荐的共享展示辅助函数。
 */

/** One printable channel shown inside recipe layer chips. */
export interface RecipeChannel {
  name: string;
  hex: string | null;
}

/** Distance thresholds that map to user-facing match-quality labels. */
const MATCH_CLOSE = 2;
const MATCH_NEAR = 5;

/** Return the i18n key describing how close a color match is. */
export function matchQualityKey(distance: number): string {
  if (distance <= MATCH_CLOSE) return "color_match_close";
  if (distance <= MATCH_NEAR) return "color_match_near";
  return "color_match_far";
}

/** Human-readable layer list, viewing face first (e.g. ``Red / White``). */
export function describeRecipeLayers(
  recipe: number[],
  channels: RecipeChannel[],
): string {
  return recipe
    .map((index) => channels[index]?.name ?? `#${index}`)
    .join(" / ");
}
