import { useRef, useState } from "react";
import { workstationInputClass } from "../components/ui/panelPrimitives";

/** Display rounded values without changing an unedited underlying value. */
export default function StudioNumberField({ label, value, disabled, min, max, onCommit }: {
  label: string;
  value: number;
  disabled: boolean;
  min?: number;
  max?: number;
  onCommit: (value: number) => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const dirty = useRef(false);
  return <label className="studio-transform-field">
    <span>{label}</span>
    <input className={workstationInputClass} type="number" step="any" min={min} max={max}
      disabled={disabled} value={draft ?? Number(value.toFixed(3))}
      onFocus={() => { dirty.current = false; setDraft(String(value)); }}
      onChange={event => { dirty.current = true; setDraft(event.target.value); }}
      onKeyDown={event => {
        if (event.key === "Enter") event.currentTarget.blur();
        if (event.key === "Escape") { dirty.current = false; event.currentTarget.blur(); }
      }}
      onBlur={event => {
        if (dirty.current && event.currentTarget.validity.valid && event.currentTarget.value !== "") {
          const next = event.currentTarget.valueAsNumber;
          if (Number.isFinite(next) && next !== value) onCommit(next);
        }
        setDraft(null);
      }} />
  </label>;
}
