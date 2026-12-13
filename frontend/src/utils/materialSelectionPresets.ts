import type { SavedMaterialLibraryItem } from "../api/types";

const STORAGE_KEY = "lumina_material_selection_presets_v1";
export const MATERIAL_PRESET_NAME_LIMIT = 60;

type MaterialReference = { directory: string; profileId?: string };

export interface MaterialSelectionPreset {
  name: string;
  materials: MaterialReference[];
}

export function materialPresetNameKey(name: string): string {
  return name.trim().normalize("NFKC").toLowerCase();
}

function parseReference(value: unknown): MaterialReference | null {
  if (!value || typeof value !== "object") return null;
  const { directory, profileId } = value as Record<string, unknown>;
  if (typeof directory !== "string" || !directory.trim()) return null;
  if (typeof profileId === "string" && profileId.trim()) {
    return { directory, profileId };
  }
  return { directory };
}

export function loadMaterialSelectionPresets(): MaterialSelectionPreset[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "[]");
    if (!Array.isArray(value)) return [];
    const presets: MaterialSelectionPreset[] = [];
    const names = new Set<string>();
    for (const entry of value) {
      if (typeof entry?.name !== "string" || !Array.isArray(entry.materials)) continue;
      const name = entry.name.trim();
      const key = materialPresetNameKey(name);
      if (!key || name.length > MATERIAL_PRESET_NAME_LIMIT || names.has(key)) continue;
      const materials = (entry.materials as unknown[]).map(parseReference);
      if (!materials.length || !materials.every((material): material is MaterialReference => material !== null)) continue;
      presets.push({ name, materials });
      names.add(key);
    }
    return presets;
  } catch {
    return [];
  }
}

export function writeMaterialSelectionPresets(presets: MaterialSelectionPreset[]): boolean {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(presets));
    return true;
  } catch {
    return false;
  }
}

export function snapshotMaterialSelection(
  selection: readonly string[],
  catalog: ReadonlyMap<string, SavedMaterialLibraryItem>,
): MaterialReference[] | null {
  if (!selection.length) return null;
  const references: MaterialReference[] = [];
  for (const directory of new Set(selection)) {
    const item = catalog.get(directory);
    if (!item) return null;
    const profileId = item.material_profile_id?.trim();
    references.push(profileId ? { directory, profileId } : { directory });
  }
  return references;
}

export function resolveMaterialSelection(
  preset: MaterialSelectionPreset,
  catalog: ReadonlyMap<string, SavedMaterialLibraryItem>,
): { selection: string[]; unavailable: number } {
  const byProfile = new Map<string, string | null>();
  for (const item of catalog.values()) {
    const id = item.material_profile_id?.trim();
    if (id) byProfile.set(id, byProfile.has(id) ? null : item.directory_name);
  }
  const selection = new Set<string>();
  const productIds = new Set<string>();
  let unavailable = 0;
  for (const { directory, profileId } of preset.materials) {
    const entry = catalog.get(directory);
    const match = !profileId
      ? entry?.directory_name
      : entry?.material_profile_id?.trim() === profileId
        ? entry.directory_name
        : byProfile.get(profileId);
    // Mirror the picker: only a nonempty product ID identifies a shared product.
    const productId = match ? catalog.get(match)?.material_product_id?.trim() : undefined;
    if (!match || selection.has(match) || (productId && productIds.has(productId))) {
      unavailable += 1;
      continue;
    }
    selection.add(match);
    if (productId) productIds.add(productId);
  }
  return { selection: [...selection], unavailable };
}
