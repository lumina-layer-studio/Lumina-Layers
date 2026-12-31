import { useEffect, useState } from "react";
import { backingThicknessMm } from "../../utils/printLayers";
import apiClient from "../../api/client";

interface FrameSpec {
  width: number;
  enable_outline?: boolean;
  enable_inner_outline?: boolean;
  inner_outline_width?: number;
  pitch: number;
  backing: number;
  optical: number;
  face: "up" | "down" | "double";
  scale_x: number;
  scale_y: number;
  heights?: Record<string, number>;
  heightmap_max?: number;
  wire?: number;
}

export interface OutlineFrame {
  session_id: string;
  editor_content_revision: number;
  positions: number[];
  indices: number[];
  bands: { start: number; stop: number; owner: "backing" | "outline" }[];
  face: FrameSpec["face"];
  total: number;
  pitch: number;
  color_layers: number;
  /** Relief columns end at their own fraction of the total height. */
  stepped?: boolean;
}

export function displayFrameBands(frame: OutlineFrame, through: boolean) {
  const { total, pitch, face } = frame;
  const bands = through ? [{ start: 0, stop: total, owner: "outline" }] : frame.bands;
  const offset = face === "double" ? frame.color_layers : 0;
  return bands.map(({ start, stop, owner }) => ({
    owner,
    zMin: (face === "down" ? total - stop : start - offset) * pitch,
    zMax: (face === "down" ? total - start : stop - offset) * pitch,
  }));
}

/** Clip a stepped relief frame to one band, in that band's unit-height space. */
export function clipSteppedFrame(frame: OutlineFrame, { zMin, zMax }: { zMin: number; zMax: number }) {
  const positions = Float32Array.from(frame.positions);
  const height = frame.total * frame.pitch;
  for (let i = 2; i < positions.length; i += 3) {
    positions[i] = Math.min(1, Math.max(0, (positions[i] * height - zMin) / (zMax - zMin)));
  }
  return positions;
}

export function useOutlineFrame(session: string | null, revision: number, asset: string, spec: FrameSpec) {
  const [result, setResult] = useState<{ key: string; frame: OutlineFrame } | null>(null);
  const payload = JSON.stringify({
    ...spec, backing: backingThicknessMm(spec.backing, spec.pitch), editor_content_revision: revision,
  });
  const key = JSON.stringify([session, asset, payload]);
  useEffect(() => {
    if (!session) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      void apiClient.post<OutlineFrame>(`/convert/outline-frame/${encodeURIComponent(session)}`,
        JSON.parse(payload), { signal: controller.signal, suppressClientLog: true, suppressErrorTicket: true },
      ).then(({ data }) => {
        if (!controller.signal.aborted && data.session_id === session && data.editor_content_revision === revision
          && data.positions.length && data.indices.length && data.bands.length) setResult({ key, frame: data });
      }).catch(() => { /* Older preview caches use the local approximation. */ });
    }, 100);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [session, revision, key, payload]);
  return result?.key === key ? result.frame : null;
}
