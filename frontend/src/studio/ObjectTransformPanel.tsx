import { useRef, useState } from "react";
import { useStore } from "zustand";
import Checkbox from "../components/ui/Checkbox";
import { workstationInputClass } from "../components/ui/panelPrimitives";
import { useI18n } from "../i18n/context";
import { getProjectWorkspace } from "../plate/workspace";

/** Keep unrounded model values until a user actually edits the field. */
function TransformNumber({ label, value, disabled, positive = false, onCommit }: {
  label: string; value: number; disabled: boolean; positive?: boolean; onCommit: (value: number) => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const cancelled = useRef(false);
  const dirty = useRef(false);
  return <label className="studio-transform-field"><span>{label}</span>
    <input className={workstationInputClass} type="number" step="any" min={positive ? 0.1 : undefined}
      disabled={disabled} value={draft ?? Number(value.toFixed(3))}
      onFocus={() => { cancelled.current = false; dirty.current = false; setDraft(String(value)); }}
      onChange={event => { dirty.current = true; setDraft(event.target.value); }}
      onKeyDown={event => {
        if (event.key === "Enter") event.currentTarget.blur();
        if (event.key === "Escape") { cancelled.current = true; event.currentTarget.blur(); }
      }}
      onBlur={() => {
        if (dirty.current && !cancelled.current && draft !== null && draft.trim() !== "") {
          const next = Number(draft);
          if (Number.isFinite(next) && (!positive || next > 0) && next !== value) onCommit(next);
        }
        setDraft(null);
      }} />
  </label>;
}

export default function ObjectTransformPanel() {
  const { t } = useI18n();
  const workspace = getProjectWorkspace();
  const current = useStore(workspace.project, state => state.document.objects.find(object => object.id === state.selectedObjectId));
  const busy = useStore(workspace.ui, state => state.busy);
  if (!current) return null;
  const transform = current.transform;
  return <section className="studio-transform-panel" aria-label={t("layout_transform")}>
    <h3 className="studio-group-heading" title={t("layout_coordinates")}>{t("layout_transform")}</h3>
    <div className="studio-transform-grid" key={current.id}>
      <TransformNumber label="X (mm)" value={transform.xMm} disabled={busy} onCommit={xMm => void workspace.transformObject(current.id, { xMm })} />
      <TransformNumber label="Y (mm)" value={transform.yMm} disabled={busy} onCommit={yMm => void workspace.transformObject(current.id, { yMm })} />
      <TransformNumber label={t("layout_width")} value={transform.widthMm} disabled={busy} positive onCommit={widthMm => void workspace.transformObject(current.id, { widthMm })} />
      <TransformNumber label={t("layout_height")} value={transform.heightMm} disabled={busy} positive onCommit={heightMm => void workspace.transformObject(current.id, { heightMm })} />
      <TransformNumber label={t("layout_rotation")} value={transform.rotationDeg} disabled={busy} onCommit={rotationDeg => void workspace.transformObject(current.id, { rotationDeg })} />
    </div>
    <div className="mt-1">
      <Checkbox label={t("layout_lock_ratio")} checked={transform.lockAspectRatio} disabled={busy}
        onChange={lockAspectRatio => void workspace.transformObject(current.id, { lockAspectRatio })} />
    </div>
  </section>;
}
