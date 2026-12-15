import { useEffect } from "react";
import { shallow, useShallow } from "zustand/shallow";
import { prepareDynamicMaterialCatalog } from "../api/materialCache";
import { isTransientWarmupError } from "../api/requestRetryAdapter";
import { useConverterStore } from "../stores/converter";
import { boundProjectResources } from "../stores/converter/project";
import { buildMaterialSourceParams, isDynamicMaterialActive } from "../stores/converter/sources";

type Selection = readonly [
  archive: File | null, backing: number, backingName: string | undefined, height: number, min: number, max: number, ...names: string[],
];

interface Warmup {
  selection: Selection;
  subscribers: number;
  cancel: () => void;
}

const warmups = new Set<Warmup>();
let running = Promise.resolve();

async function prepare(selection: Selection, signal: AbortSignal): Promise<void> {
  if (signal.aborted) return;
  const [projectMaterials, backingMaterialIndex, backingMaterialName, layerHeightMm, minLayers, maxLayers, ...materialDirectoryNames] = selection;
  const params = { projectMaterials, backingMaterialIndex, ...(backingMaterialName ? { backingMaterialName } : {}), layerHeightMm, minLayers, maxLayers, materialDirectoryNames };
  try {
    await prepareDynamicMaterialCatalog(params, signal);
  } catch (error) {
    if (signal.aborted || !isTransientWarmupError(error)) return;
    await new Promise<void>(resolve => {
      const finish = () => {
        window.clearTimeout(timer);
        signal.removeEventListener("abort", finish);
        resolve();
      };
      const timer = window.setTimeout(finish, 400);
      signal.addEventListener("abort", finish, { once: true });
    });
    if (!signal.aborted) await prepareDynamicMaterialCatalog(params, signal);
  }
}

function subscribe(selection: Selection): () => void {
  let warmup = Array.from(warmups).find(entry => shallow(entry.selection, selection));
  if (!warmup) {
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      // Serialize palette builds. Preview can build the catalog if both attempts fail.
      running = running.then(() => prepare(selection, controller.signal)).catch(() => {});
    }, 500);
    warmup = {
      selection,
      subscribers: 0,
      cancel: () => {
        window.clearTimeout(timer);
        controller.abort();
      },
    };
    warmups.add(warmup);
  }
  const entry = warmup;
  entry.subscribers++;
  return () => {
    if (--entry.subscribers === 0) {
      warmups.delete(entry);
      entry.cancel();
    }
  };
}

/** Start palette-only work while the user is setting up their image. */
export function useDynamicMaterialCatalog(enabled: boolean): void {
  const selection = useConverterStore(useShallow((state): Selection | null => {
    if (!enabled || !isDynamicMaterialActive(state) || !state.selectedMaterialDirNames.length) return null;
    const params = buildMaterialSourceParams(state);
    return [
      boundProjectResources(state).materials, params.material_backing_material_index, params.material_backing_material_dir_name,
      params.material_layer_height_mm, params.material_min_layer_count, params.material_max_layer_count,
      ...params.selected_materials,
    ];
  }));
  useEffect(() => selection ? subscribe(selection) : undefined, [selection]);
}
