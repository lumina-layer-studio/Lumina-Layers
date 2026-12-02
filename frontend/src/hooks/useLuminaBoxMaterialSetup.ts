import { useCallback, useEffect, useRef, useState } from "react";
import { createLuminaBoxBlackWhitePair, createLuminaBoxMaterialDataset, listLuminaBoxBackingMaterials,
  type LuminaBoxBackingMaterial, type LuminaBoxMaterialDataset } from "../api/luminaBoxMaterials";
import { listBackedGradientDatasets } from "../api/luminaBoxBackedGradient";

const DRAFT_KEY = "lumina-box-new-material-v1";
const BACKING_MEMORY_KEY = "lumina-box-backing-selection-v1";

export interface BoxMaterialDraft {
  name: string; brand: string; material_type: string;
  whiteId: string; blackId: string; whiteName: string; blackName: string;
}
interface BackingSelectionMemory {
  whiteId: string;
  blackId: string;
}

const empty: BoxMaterialDraft = { name: "", brand: "", material_type: "PLA", whiteId: "", blackId: "", whiteName: "", blackName: "" };

function readObject(key: string): Record<string, unknown> {
  try { return JSON.parse(localStorage.getItem(key) ?? "{}") ?? {}; } catch { return {}; }
}

function restoreBackingMemory(): Partial<BackingSelectionMemory> {
  const saved = readObject(BACKING_MEMORY_KEY);
  const legacy = readObject(DRAFT_KEY);
  const selection: Partial<BackingSelectionMemory> = {};
  for (const key of ["whiteId", "blackId"] as const) {
    if (typeof saved[key] === "string") selection[key] = saved[key];
    else if (typeof legacy[key] === "string" && legacy[key]) selection[key] = legacy[key];
  }
  return selection;
}

function restore(): BoxMaterialDraft {
  const saved = readObject(DRAFT_KEY);
  const draft = { ...empty };
  for (const field of Object.keys(empty) as (keyof BoxMaterialDraft)[]) {
    if (typeof saved[field] === "string") draft[field] = saved[field];
  }
  return draft;
}

function backingTimestamp(item: LuminaBoxBackingMaterial): number {
  const raw = item.updated_at || item.created_at;
  if (!raw) return Number.NEGATIVE_INFINITY;
  const parsed = Date.parse(raw);
  return Number.isFinite(parsed) ? parsed : Number.NEGATIVE_INFINITY;
}

/** Pick the most recently updated/created ready backing (SQLite rowid order breaks ties toward newer items). */
function pickLatestBacking(choices: LuminaBoxBackingMaterial[]): LuminaBoxBackingMaterial | undefined {
  if (choices.length <= 1) return choices[0];
  let best = choices[choices.length - 1];
  let bestTime = backingTimestamp(best);
  for (let index = choices.length - 2; index >= 0; index -= 1) {
    const candidate = choices[index];
    const candidateTime = backingTimestamp(candidate);
    if (candidateTime > bestTime) {
      best = candidate;
      bestTime = candidateTime;
    }
  }
  return best;
}

function extractPairIds(dataset: LuminaBoxMaterialDataset): BackingSelectionMemory | null {
  const workflow = dataset.workflow;
  if (workflow?.kind !== "backing_material") return null;
  if (workflow.material_symbol === "W") {
    return { whiteId: workflow.backing_material_id, blackId: workflow.opposite_material_id };
  }
  return { whiteId: workflow.opposite_material_id, blackId: workflow.backing_material_id };
}

export function useLuminaBoxMaterialSetup() {
  const [draft, setDraft] = useState(restore);
  const [backings, setBackings] = useState<LuminaBoxBackingMaterial[]>([]);
  const [mode, setMode] = useState<"material" | "backings">("material");
  const [loading, setLoading] = useState(true);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState("");
  const live = useRef(false);
  const submitting = useRef(false);
  const created = useRef<{ key: string; dataset: LuminaBoxMaterialDataset } | null>(null);
  const [initialSelection] = useState(restoreBackingMemory);
  const selection = useRef(initialSelection);
  const revision = useRef(0);
  const generation = useRef(0);
  const remember = useCallback((values: Partial<BackingSelectionMemory>) => {
    selection.current = { ...selection.current, ...values };
    try { localStorage.setItem(BACKING_MEMORY_KEY, JSON.stringify(selection.current)); } catch { /* Form stays editable. */ }
  }, []);
  const rememberBackings = useCallback((whiteId: string, blackId: string) => remember({ whiteId, blackId }), [remember]);
  const refresh = useCallback(async () => {
    const ticket = ++revision.current;
    setLoading(true);
    try {
      const items = (await listLuminaBoxBackingMaterials()).filter(item => item.status === "ready");
      if (ticket !== revision.current || !live.current) return;
      setBackings(items);
      setDraft(previous => {
        const selected = { ...previous };
        for (const [role, field] of [["W", "whiteId"], ["K", "blackId"]] as const) {
          const choices = items.filter(item => item.role === role);
          const wanted = selection.current[field];
          selected[field] = wanted === "" ? "" : choices.find(item => item.material_id === wanted)?.material_id
            ?? pickLatestBacking(choices)?.material_id ?? "";
        }
        return selected;
      });
      setError("");
    } catch { if (ticket === revision.current && live.current) setError("box_setup_load_failed"); }
    finally { if (ticket === revision.current && live.current) setLoading(false); }
  }, []);

  useEffect(() => {
    live.current = true;
    void refresh();
    return () => { live.current = false; generation.current += 1; revision.current += 1; };
  }, [refresh]);
  useEffect(() => {
    try { localStorage.setItem(DRAFT_KEY, JSON.stringify(draft)); } catch { /* Form stays editable. */ }
  }, [draft]);
  const update = useCallback((field: keyof BoxMaterialDraft, value: string) => {
    if (field === "whiteId" || field === "blackId") remember({ [field]: value });
    setDraft(previous => ({ ...previous, [field]: value }));
    setError("");
  }, [remember]);

  const validBackings = ["W", "K"].every((role) => backings.some((item) => item.role === role
    && item.material_id === (role === "W" ? draft.whiteId : draft.blackId)));
  const canCreate = mode === "material" ? !!draft.name.trim() && validBackings
    : !!draft.whiteName.trim() && !!draft.blackName.trim();

  const create = async () => {
    const ticket = generation.current;
    if (!live.current || !canCreate || submitting.current) return null;
    submitting.current = true; setCreating(true); setError("");
    const metadata = { brand: draft.brand.trim(), material_type: draft.material_type.trim() };
    try {
      const key = JSON.stringify([mode, draft]);
      const dataset = created.current?.key === key ? created.current.dataset : mode === "material" ? await createLuminaBoxMaterialDataset({ ...metadata, name: draft.name.trim(),
        white_backing_id: draft.whiteId, black_backing_id: draft.blackId })
        : await createLuminaBoxBlackWhitePair({ white: { ...metadata, name: draft.whiteName.trim() }, black: { ...metadata, name: draft.blackName.trim() } });
      if (ticket !== generation.current) return null;
      created.current = { key, dataset };
      let partner: LuminaBoxMaterialDataset | undefined;
      if (mode === "backings") {
        const flow = dataset.workflow;
        const pair = extractPairIds(dataset);
        if (!pair || flow?.kind !== "backing_material") throw new Error("box_setup_create_failed");
        remember(pair);
        // The original registration keeps its creation dataset across later material versions.
        const [registry, datasets] = await Promise.all([listLuminaBoxBackingMaterials(), listBackedGradientDatasets()]);
        if (ticket !== generation.current) return null;
        const partnerId = registry.find(item => item.material_id === flow.opposite_material_id)?.dataset_id;
        partner = (datasets as LuminaBoxMaterialDataset[]).find(item => item.dataset_id === partnerId
          && item.workflow?.kind === "backing_material" && item.workflow.material_symbol !== flow.material_symbol
          && item.workflow.opposite_material_id === flow.backing_material_id && item.workflow.backing_material_id === flow.opposite_material_id);
        if (!partner) throw new Error("box_setup_create_failed");
      }
      created.current = null;
      return { dataset, partner };
    } catch { if (live.current) setError("box_setup_create_failed"); return null; }
    finally { submitting.current = false; if (live.current) setCreating(false); }
  };

  const nextMaterial = useCallback(() => {
    setDraft((previous) => ({ ...previous, name: "" }));
    setMode("material");
    void refresh();
  }, [refresh]);

  return {
    draft, update, backings, mode, setMode, loading, creating, error, canCreate, validBackings,
    refresh, rememberBackings, create, nextMaterial,
  };
}

export type BoxMaterialSetup = ReturnType<typeof useLuminaBoxMaterialSetup>;
