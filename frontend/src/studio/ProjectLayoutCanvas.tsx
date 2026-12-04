import { useEffect, useId, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";
import { useStore } from "zustand";
import Button from "../components/ui/Button";
import { workstationInputClass } from "../components/ui/panelPrimitives";
import { useI18n } from "../i18n/context";
import { fitsPlate } from "../plate/document";
import { inspectLayout } from "../plate/layout";
import type { ObjectDocument, ObjectTransform } from "../plate/types";
import { getProjectWorkspace } from "../plate/workspace";

function Artwork({ object }: { object: ObjectDocument }) {
  const { t } = useI18n();
  const workspace = getProjectWorkspace();
  let file: File | null = null;
  try { file = workspace.assets.get(object.workingImage.assetId); } catch { /* Show the missing artwork in place. */ }
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!file) { setUrl(null); return; }
    const next = URL.createObjectURL(file);
    setUrl(next);
    setFailed(false);
    return () => URL.revokeObjectURL(next);
  }, [file]);
  const { widthMm: width, heightMm: height } = object.transform;
  return <>
    <rect x={-width / 2} y={-height / 2} width={width} height={height} className="studio-artwork-background" />
    {url && !failed ? <image href={url} x={-width / 2} y={-height / 2} width={width} height={height}
      preserveAspectRatio="none" onError={() => setFailed(true)} pointerEvents="none" />
      : <text className="studio-artwork-unavailable" textAnchor="middle" dominantBaseline="middle" fontSize={Math.min(width / 9, height / 5, 5)}>{t("layout_image_unavailable")}</text>}
  </>;
}

type Gesture = {
  pointerId: number; objectId: string; projectId: string; epoch: number;
  start: { x: number; y: number }; original: ObjectTransform; current: ObjectTransform;
  mode: "move" | "resize" | "rotate"; handle?: [number, number]; activated: Promise<boolean>;
};
const RESIZE_HANDLES: Array<[number, number]> = [[-1, -1], [0, -1], [1, -1], [-1, 0], [1, 0], [-1, 1], [0, 1], [1, 1]];

/** Only local pointer drafts live here; committed layout belongs to the project document. */
export default function ProjectLayoutCanvas() {
  const { t } = useI18n();
  const workspace = getProjectWorkspace();
  const document = useStore(workspace.project, state => state.document);
  const selected = useStore(workspace.project, state => state.selectedObjectId);
  const busy = useStore(workspace.ui, state => state.busy);
  const epoch = useStore(workspace.project, state => state.projectEpoch);
  const [draft, setDraft] = useState<{ objectId: string; transform: ObjectTransform } | null>(null);
  const [gapMm, setGapMm] = useState("2");
  const svg = useRef<SVGSVGElement>(null);
  const gesture = useRef<Gesture | null>(null);
  const gridId = useId().replaceAll(":", "");
  const { widthMm: width, heightMm: height } = document.plate;
  const margin = Math.max(width, height) * .075;
  const handleSize = Math.max(width, height) / 100;
  const objects = document.objects.filter(object => object.placement === "plate").map(object =>
    draft?.objectId === object.id ? { ...object, transform: draft.transform } : object);
  const outOfBounds = objects.filter(object => !fitsPlate(object, document.plate));
  const overlapping = inspectLayout({ ...document, objects }).overlappingBounds;

  useEffect(() => {
    if (gesture.current && (gesture.current.projectId !== document.id || gesture.current.epoch !== epoch ||
      !document.objects.some(object => object.id === gesture.current?.objectId && object.placement === "plate"))) {
      gesture.current = null;
      setDraft(null);
    }
  }, [document, epoch]);

  const point = (event: ReactPointerEvent) => {
    const matrix = svg.current?.getScreenCTM();
    if (!matrix) return null;
    const local = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
    return { x: local.x, y: height - local.y };
  };
  const begin = (event: ReactPointerEvent, object: ObjectDocument, mode: Gesture["mode"], handle?: [number, number]) => {
    if (busy || event.button !== 0 || gesture.current) return;
    const start = point(event);
    if (!start) return;
    event.preventDefault();
    event.stopPropagation();
    svg.current?.setPointerCapture(event.pointerId);
    const activated = selected === object.id ? Promise.resolve(true) : workspace.activate(object.id);
    gesture.current = { pointerId: event.pointerId, objectId: object.id, projectId: document.id, epoch,
      start, original: object.transform, current: object.transform, mode, handle, activated };
  };
  const move = (event: ReactPointerEvent) => {
    const active = gesture.current;
    const cursor = point(event);
    if (!active || active.pointerId !== event.pointerId || !cursor) return;
    const original = active.original;
    let next = { ...original };
    if (active.mode === "move") {
      next.xMm += cursor.x - active.start.x;
      next.yMm += cursor.y - active.start.y;
    } else if (active.mode === "rotate") {
      const startAngle = Math.atan2(active.start.y - original.yMm, active.start.x - original.xMm);
      const nextAngle = Math.atan2(cursor.y - original.yMm, cursor.x - original.xMm);
      next.rotationDeg += (nextAngle - startAngle) * 180 / Math.PI;
      if (event.shiftKey) next.rotationDeg = Math.round(next.rotationDeg / 15) * 15;
    } else if (active.handle) {
      const angle = original.rotationDeg * Math.PI / 180;
      const dx = cursor.x - original.xMm;
      const dy = cursor.y - original.yMm;
      const localX = dx * Math.cos(angle) + dy * Math.sin(angle);
      const localY = -dx * Math.sin(angle) + dy * Math.cos(angle);
      const [hx, hy] = active.handle;
      // SVG handle Y points down; model coordinates point up.
      const w = hx ? Math.max(.1, localX * hx * 2) : original.widthMm;
      const h = hy ? Math.max(.1, -localY * hy * 2) : original.heightMm;
      if (original.lockAspectRatio) {
        const scale = !hx ? h / original.heightMm : !hy ? w / original.widthMm :
          Math.abs(w / original.widthMm - 1) >= Math.abs(h / original.heightMm - 1) ? w / original.widthMm : h / original.heightMm;
        next = { ...next, widthMm: original.widthMm * scale, heightMm: original.heightMm * scale };
      } else next = { ...next, widthMm: w, heightMm: h };
    }
    active.current = next;
    setDraft({ objectId: active.objectId, transform: next });
  };
  const finish = async (event: ReactPointerEvent, cancel = false) => {
    const active = gesture.current;
    if (!active || active.pointerId !== event.pointerId) return;
    gesture.current = null;
    if (svg.current?.hasPointerCapture(event.pointerId)) svg.current.releasePointerCapture(event.pointerId);
    if (!cancel && await active.activated) {
      const state = workspace.project.getState();
      if (state.document.id === active.projectId && state.projectEpoch === active.epoch && active.current !== active.original) {
        await workspace.transformObject(active.objectId, active.current, active.original);
      }
    }
    setDraft(null);
  };

  return <div className="studio-layout" data-testid="project-layout">
    <div className="studio-layout-toolbar">
      <span className="studio-muted">{t("layout_working_image")} · {width} × {height} {t("layout_mm")}</span>
      <label className="studio-layout-gap">{t("layout_gap")}<input className={workstationInputClass} type="number" min="0" step="0.5"
        value={gapMm} disabled={busy} onChange={event => setGapMm(event.target.value)} /> <span>{t("layout_mm")}</span></label>
      <Button size="sm" label={t("layout_arrange")} disabled={busy || objects.length === 0 || gapMm.trim() === "" || !Number.isFinite(Number(gapMm)) || Number(gapMm) < 0}
        onClick={() => void workspace.arrange({ gapMm: Number(gapMm) })} />
    </div>
    <svg ref={svg} className="studio-layout-svg" viewBox={`${-margin} ${-margin} ${width + margin * 2} ${height + margin * 2}`}
      role="group" aria-label={t("layout_canvas")} onPointerMove={move} onPointerUp={event => void finish(event)}
      onPointerCancel={event => void finish(event, true)} onLostPointerCapture={event => { if (gesture.current) void finish(event, true); }}>
      <defs><pattern id={gridId} width="10" height="10" patternUnits="userSpaceOnUse"><path d="M 10 0 L 0 0 0 10" fill="none" className="studio-layout-grid" strokeWidth=".25" /></pattern></defs>
      <rect width={width} height={height} className="studio-layout-plate" onClick={() => { if (!busy) void workspace.deselect(); }} />
      <rect width={width} height={height} fill={`url(#${gridId})`} pointerEvents="none" />
      <path d={`M 0 ${height - 14} V ${height} H 14`} className="studio-layout-axis" fill="none" strokeWidth=".6" />
      <text x="-2" y={height + 6} textAnchor="end" className="studio-layout-axis-label">0</text>
      <text x="16" y={height + 6} className="studio-layout-axis-label">{t("layout_x_direction")}</text>
      <text x="-3" y={height - 16} textAnchor="end" className="studio-layout-axis-label">{t("layout_y_direction")}</text>
      {objects.map(object => {
        const transform = object.transform;
        const isSelected = selected === object.id;
        const outside = !fitsPlate(object, document.plate);
        return <g key={object.id} transform={`translate(${transform.xMm} ${height - transform.yMm}) rotate(${-transform.rotationDeg})`}
          className="studio-layout-object" data-object-id={object.id} data-selected={isSelected} data-outside={outside}
          role="button" tabIndex={busy ? -1 : 0} aria-label={object.name} aria-pressed={isSelected} aria-disabled={busy}
          onPointerDown={event => begin(event, object, "move")} onKeyDown={event => {
            if (!busy && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); void workspace.activate(object.id); }
          }}>
          <title>{object.name}{outside ? ` · ${t("layout_out_of_bounds")}` : ""}</title>
          <Artwork object={object} />
          <rect x={-transform.widthMm / 2} y={-transform.heightMm / 2} width={transform.widthMm} height={transform.heightMm}
            fill="transparent" className="studio-layout-object-border" strokeWidth={isSelected ? .8 : .35} vectorEffect="non-scaling-stroke" />
          {isSelected && <g className="studio-layout-handles">
            <path d={`M -${handleSize * 2} 0 H ${handleSize * 2} M 0 -${handleSize * 2} V ${handleSize * 2}`} className="studio-layout-centre" strokeWidth=".6" pointerEvents="none" />
            <path d={`M 0 ${-transform.heightMm / 2} V ${-transform.heightMm / 2 - handleSize * 7}`} className="studio-layout-centre" strokeWidth=".4" pointerEvents="none" />
            <circle cx="0" cy={-transform.heightMm / 2 - handleSize * 7} r={handleSize * 1.5} className="studio-layout-rotate" onPointerDown={event => begin(event, object, "rotate")} />
            {RESIZE_HANDLES.map(([x, y]) => <rect key={`${x},${y}`} x={x * transform.widthMm / 2 - handleSize} y={y * transform.heightMm / 2 - handleSize}
              width={handleSize * 2} height={handleSize * 2} className="studio-layout-resize" data-handle={`${x},${y}`}
              onPointerDown={event => begin(event, object, "resize", [x, y])} />)}
          </g>}
        </g>;
      })}
    </svg>
    {(outOfBounds.length > 0 || overlapping.length > 0 || objects.length === 0) && (
      <div className="studio-layout-hint md3-reveal" role="status">
        {outOfBounds.length > 0 && <span className="studio-layout-warning">{t("layout_out_of_bounds")}: {outOfBounds.map(object => object.name).join(", ")}</span>}
        {overlapping.length > 0 && <span className="studio-layout-warning">{t("layout_overlapping_bounds")} ({overlapping.length})</span>}
        {outOfBounds.length === 0 && overlapping.length === 0 && objects.length === 0 && t("layout_empty")}
      </div>
    )}
  </div>;
}
