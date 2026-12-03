import { useEffect, useState } from "react";
import { fetchReliefWallLayers, type ReliefWallLayers } from "../../api/reliefSidewall";
import { newestEditorContentRevision } from "./editorRevision";
import type { ConverterState } from "./types";

export function sidewallRevision(state: ConverterState): number {
  const commit = state.confirmedEditorCommit;
  return newestEditorContentRevision(
    commit?.sessionId === state.sessionId ? commit?.contentRevision : undefined,
    state.selectionDocument?.editor_content_revision,
  ) ?? 0;
}

/** An old request may finish decoding after cancellation. Only its exact owner can display it. */
export function useReliefWallLayers(sessionId: string | null, revision: number, backingSlot?: number) {
  const [result, setResult] = useState<{ layers: ReliefWallLayers; backingSlot?: number } | null>(null);
  useEffect(() => {
    setResult(null);
    if (!sessionId) return;
    const controller = new AbortController();
    void fetchReliefWallLayers(sessionId, revision, backingSlot, controller.signal).then((layers) => {
      if (!controller.signal.aborted) setResult({ layers, backingSlot });
    }).catch(() => { /* Optional atlas. The original artwork edge remains visible. */ });
    return () => controller.abort();
  }, [sessionId, revision, backingSlot]);
  return result && result.layers.session_id === sessionId
    && result.layers.editor_content_revision === revision && result.backingSlot === backingSlot
    ? result.layers : null;
}
