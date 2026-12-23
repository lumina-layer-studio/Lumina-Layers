import { useEffect, useRef, useState } from "react";

import { setBoundedCacheValue } from "../components/ui/previewHoverInspectorUtils";
import type { PreviewCanvasBuffer } from "../components/ui/previewHoverInspectorUtils";
import {
  buildPrintSimulationPlan,
  type PrintResolutionEstimate,
  type PrintSimulationPlan,
} from "../utils/printResolutionPreview";

const PRINT_SIM_CACHE_LIMIT = 10;
const SVG_HIRES_LONG_EDGE_PX = 1440;

interface UsePrintSimulationArgs {
  enabled: boolean;
  previewCanvasBuffer: PreviewCanvasBuffer | null;
  displayUrl: string | null;
  imageFile: File | null;
  originalUploadUrl: string | null;
  printEstimate: PrintResolutionEstimate;
  paletteHexes: readonly string[];
  paletteHexesKey: string;
}

export function usePrintSimulation({
  enabled,
  previewCanvasBuffer,
  displayUrl,
  imageFile,
  originalUploadUrl,
  printEstimate,
  paletteHexes,
  paletteHexesKey,
}: UsePrintSimulationArgs): {
  plan: PrintSimulationPlan | null;
  simKey: string | null;
} {
  const cacheRef = useRef<Map<string, PrintSimulationPlan>>(new Map());
  const svgHiResCacheRef = useRef<{
    url: string;
    data: Uint8ClampedArray;
    width: number;
    height: number;
  } | null>(null);
  const lastBaseKey = useRef<string | null>(null);
  const [active, setActive] = useState<{
    key: string;
    plan: PrintSimulationPlan;
  } | null>(null);

  useEffect(() => {
    cacheRef.current.clear();
    svgHiResCacheRef.current = null;
    setActive(null);
  }, [displayUrl]);

  useEffect(() => {
    if (!enabled || !previewCanvasBuffer) {
      lastBaseKey.current = null;
      setActive(null);
      return;
    }
    const bufW = previewCanvasBuffer.width;
    const bufH = previewCanvasBuffer.height;
    if (bufW <= 0 || bufH <= 0) {
      setActive(null);
      return;
    }

    const baseKey = [
      displayUrl ?? "",
      `${bufW}x${bufH}`,
      printEstimate.nozzle_size_mm,
      printEstimate.modeling_mode,
      printEstimate.arachne_enabled ? "a1" : "a0",
      printEstimate.first_layer_line_width_mm,
      printEstimate.min_feature_size_pct,
      printEstimate.min_bead_width_pct,
      paletteHexesKey,
    ].join("|");
    const simKey = `${baseKey}|${printEstimate.target_width_mm}x${printEstimate.target_height_mm}`;

    const resize = lastBaseKey.current === baseKey;
    const cachedPlan = cacheRef.current.get(simKey);
    if (cachedPlan) {
      lastBaseKey.current = baseKey;
      setActive((prev) =>
        prev?.key === simKey ? prev : { key: simKey, plan: cachedPlan },
      );
      return;
    }

    let cancelled = false;
    let worker: Worker | undefined;
    const isSvgDisplay = Boolean(
      imageFile &&
        (imageFile.type === "image/svg+xml" ||
          imageFile.name.toLowerCase().endsWith(".svg")) &&
        displayUrl &&
        displayUrl === originalUploadUrl &&
        Math.max(bufW, bufH) < SVG_HIRES_LONG_EDGE_PX,
    );

    const commitFromRgba = (data: Uint8ClampedArray, w: number, h: number) => {
      if (cancelled) return;
      try {
        const options = {
          nozzleSizeMm: printEstimate.nozzle_size_mm,
          targetWidthMm: printEstimate.target_width_mm,
          targetHeightMm: printEstimate.target_height_mm,
          modelingMode: printEstimate.modeling_mode,
          arachneEnabled: printEstimate.arachne_enabled,
          firstLayerLineWidthMm: printEstimate.first_layer_line_width_mm,
          minFeatureSizePct: printEstimate.min_feature_size_pct,
          minBeadWidthPct: printEstimate.min_bead_width_pct,
          paletteHexes: paletteHexes.length > 0 ? paletteHexes : undefined,
        };
        const commit = (plan: PrintSimulationPlan) => {
          if (cancelled) return;
          lastBaseKey.current = baseKey;
          setBoundedCacheValue(cacheRef.current, simKey, plan, PRINT_SIM_CACHE_LIMIT);
          setActive({ key: simKey, plan });
        };
        if (typeof Worker === "undefined") {
          commit(buildPrintSimulationPlan(data, w, h, options));
          return;
        }
        worker = new Worker(new URL("./printSimulationWorker.ts", import.meta.url), { type: "module" });
        worker.onmessage = ({ data }: MessageEvent<PrintSimulationPlan>) => {
          worker?.terminate();
          commit(data);
        };
        worker.onerror = () => {
          worker?.terminate();
          if (!cancelled) setActive(null);
        };
        worker.postMessage([data, w, h, options]);
      } catch {
        worker?.terminate();
        setActive(null);
      }
    };

    const readPreviewBuffer = () => {
      const srcImageData = previewCanvasBuffer.context.getImageData(0, 0, bufW, bufH);
      if (srcImageData?.data && srcImageData.data.length >= bufW * bufH * 4) {
        commitFromRgba(srcImageData.data, bufW, bufH);
      } else {
        setActive(null);
      }
    };

    const computeAndCommit = () => {
      if (isSvgDisplay && displayUrl) {
        const cachedSvg = svgHiResCacheRef.current;
        if (cachedSvg && cachedSvg.url === displayUrl) {
          commitFromRgba(cachedSvg.data, cachedSvg.width, cachedSvg.height);
          return;
        }
        const img = new Image();
        img.crossOrigin = "anonymous";
        img.onload = () => {
          if (cancelled) return;
          const nw = img.naturalWidth || bufW;
          const nh = img.naturalHeight || bufH;
          const longEdge = Math.max(nw, nh, 1);
          const scale = Math.max(1, SVG_HIRES_LONG_EDGE_PX / longEdge);
          const hiW = Math.max(2, Math.round(nw * scale));
          const hiH = Math.max(2, Math.round(nh * scale));
          const off = document.createElement("canvas");
          off.width = hiW;
          off.height = hiH;
          const offCtx = off.getContext("2d", { willReadFrequently: true });
          if (offCtx && typeof offCtx.drawImage === "function") {
            offCtx.drawImage(img, 0, 0, hiW, hiH);
            const hiData = offCtx.getImageData(0, 0, hiW, hiH);
            if (hiData?.data && hiData.data.length >= hiW * hiH * 4) {
              svgHiResCacheRef.current = {
                url: displayUrl,
                data: hiData.data,
                width: hiW,
                height: hiH,
              };
              commitFromRgba(hiData.data, hiW, hiH);
              return;
            }
          }
          readPreviewBuffer();
        };
        img.onerror = () => {
          if (cancelled) return;
          readPreviewBuffer();
        };
        img.src = displayUrl;
        return;
      }

      try {
        readPreviewBuffer();
      } catch {
        setActive(null);
      }
    };

    const timerId = resize ? window.setTimeout(computeAndCommit, 85) : undefined;
    if (!resize) computeAndCommit();
    return () => {
      cancelled = true;
      window.clearTimeout(timerId);
      worker?.terminate();
    };
  }, [
    displayUrl,
    enabled,
    imageFile,
    originalUploadUrl,
    paletteHexes,
    paletteHexesKey,
    previewCanvasBuffer,
    printEstimate,
  ]);

  return {
    plan: active?.plan ?? null,
    simKey: active?.key ?? null,
  };
}
