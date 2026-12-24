import { PLATE_PREVIEW_TOKENS } from "../theme/uiTokens";
import { fetchLayerImages, type LayerImagesResponse } from "../api/converter";
import { normalizeResourceUrl } from "../utils/resourceUrl";

export interface LayerMaskViewerDialogLayer {
  layer_index: number;
  name: string;
  url: string;
  zRangeLabel?: string | null;
  isViewingSurface?: boolean;
  isBuildPlate?: boolean;
}
import {
  buildOpticalLayerZMap,
  formatOpticalSliceZSummary,
  resolveEffectivePhysicalFace,
} from "./physicalStackPlan";
import {
  registerReleasedPlateSessionListener,
  type PlateObjectPreviewEntry,
} from "./platePreview";
import type { ObjectDocument, ObjectTransform, PlatePlan } from "./types";

export interface PlateCompositeCanvasDimensions {
  width: number;
  height: number;
}

export interface PlateObjectCanvasPlacement {
  cx: number;
  cy: number;
  width: number;
  height: number;
  rotationRad: number;
}

export interface ResolvedPlateObjectPreviewSource {
  object: ObjectDocument;
  sessionId: string;
  overallUrl: string | null;
  layerHeightMm: number;
  spacerThick: number;
  structureMode: string;
  preloadedLayers?: Array<{ layer_index: number; name: string; url: string }>;
}

export interface CompositePlateLayerItem {
  object: ObjectDocument;
  imageUrl: string;
}

export interface PlateLayerCompositeResult {
  overallUrl: string | null;
  layers: LayerMaskViewerDialogLayer[];
  layerHeightMm: number;
  totalPlacedObjects: number;
  readyObjectCount: number;
  createdObjectUrls: string[];
}

const SESSION_LAYER_CACHE_LIMIT = 64;
const sessionLayerImagesCache = new Map<string, LayerImagesResponse>();

registerReleasedPlateSessionListener((releasedSessionId) => {
  const prefix = `${releasedSessionId}::`;
  for (const key of sessionLayerImagesCache.keys()) {
    if (key.startsWith(prefix)) {
      sessionLayerImagesCache.delete(key);
    }
  }
});

export function clearPlateLayerImagesCache(): void {
  sessionLayerImagesCache.clear();
}

export function computePlateCompositeDimensions(
  plateWidthMm: number,
  plateHeightMm: number,
  maxDimension = 1024,
): PlateCompositeCanvasDimensions {
  const safeW = Number.isFinite(plateWidthMm) && plateWidthMm > 0 ? plateWidthMm : 256;
  const safeH = Number.isFinite(plateHeightMm) && plateHeightMm > 0 ? plateHeightMm : 256;
  const clampedMax = Math.max(256, Math.round(maxDimension));
  if (safeW >= safeH) {
    return {
      width: clampedMax,
      height: Math.max(64, Math.round((safeH / safeW) * clampedMax)),
    };
  }
  return {
    width: Math.max(64, Math.round((safeW / safeH) * clampedMax)),
    height: clampedMax,
  };
}

/**
 * Map centre-anchored plate coordinates (origin bottom-left, +Y up, +rot CCW)
 * to 2D canvas coordinates (origin top-left, +Y down, +rot CW).
 */
export function computePlateObjectCanvasPlacement(
  transform: Pick<ObjectTransform, "xMm" | "yMm" | "widthMm" | "heightMm" | "rotationDeg">,
  plate: Pick<PlatePlan, "widthMm" | "heightMm">,
  canvasWidth: number,
  canvasHeight: number,
): PlateObjectCanvasPlacement {
  const plateW = Number.isFinite(plate.widthMm) && plate.widthMm > 0 ? plate.widthMm : 256;
  const plateH = Number.isFinite(plate.heightMm) && plate.heightMm > 0 ? plate.heightMm : 256;
  const xMm = Number.isFinite(transform.xMm) ? transform.xMm : plateW / 2;
  const yMm = Number.isFinite(transform.yMm) ? transform.yMm : plateH / 2;
  const widthMm = Number.isFinite(transform.widthMm) && transform.widthMm > 0 ? transform.widthMm : 1;
  const heightMm = Number.isFinite(transform.heightMm) && transform.heightMm > 0 ? transform.heightMm : 1;
  const rotationDeg = Number.isFinite(transform.rotationDeg) ? transform.rotationDeg : 0;

  return {
    cx: (xMm / plateW) * canvasWidth,
    cy: ((plateH - yMm) / plateH) * canvasHeight,
    width: (widthMm / plateW) * canvasWidth,
    height: (heightMm / plateH) * canvasHeight,
    rotationRad: (-rotationDeg * Math.PI) / 180,
  };
}

export function resolvePlacedPlatePreviewSources(options: {
  objects: readonly ObjectDocument[];
  entries: Record<string, PlateObjectPreviewEntry>;
  selectedObjectId: string | null;
  liveConverter: {
    sessionId: string | null;
    previewImageUrl: string | null;
    previewBaseImageUrl: string | null;
    layerImages: Array<{ layer_index: number; name: string; url: string }>;
    layerHeightMm: number;
    spacerThick: number;
    structureMode: string;
  };
}): {
  placedObjects: ObjectDocument[];
  readySources: ResolvedPlateObjectPreviewSource[];
} {
  const placedObjects = options.objects.filter((obj) => obj.placement === "plate");
  const readySources: ResolvedPlateObjectPreviewSource[] = [];

  for (const object of placedObjects) {
    const entry = options.entries[object.id];
    const isLiveSelected =
      options.selectedObjectId === object.id && Boolean(options.liveConverter.sessionId);

    if (entry && entry.status === "ready" && entry.sessionId) {
      const overallUrl = normalizeResourceUrl(
        entry.previewBaseImageUrl ?? entry.previewImageUrl,
      );
      const useLiveLayers =
        isLiveSelected &&
        options.liveConverter.sessionId === entry.sessionId &&
        options.liveConverter.layerImages.length > 0;
      readySources.push({
        object,
        sessionId: entry.sessionId,
        overallUrl,
        layerHeightMm: entry.layerHeightMm > 0 ? entry.layerHeightMm : options.liveConverter.layerHeightMm,
        spacerThick: Number.isFinite(entry.spacerThick) ? entry.spacerThick : options.liveConverter.spacerThick,
        structureMode: entry.structureMode || options.liveConverter.structureMode,
        ...(useLiveLayers ? { preloadedLayers: options.liveConverter.layerImages } : {}),
      });
      continue;
    }

    if (
      isLiveSelected &&
      options.liveConverter.sessionId &&
      (options.liveConverter.previewBaseImageUrl || options.liveConverter.previewImageUrl)
    ) {
      readySources.push({
        object,
        sessionId: options.liveConverter.sessionId,
        overallUrl: normalizeResourceUrl(
          options.liveConverter.previewBaseImageUrl ?? options.liveConverter.previewImageUrl,
        ),
        layerHeightMm: options.liveConverter.layerHeightMm,
        spacerThick: options.liveConverter.spacerThick,
        structureMode: options.liveConverter.structureMode,
        ...(options.liveConverter.layerImages.length > 0
          ? { preloadedLayers: options.liveConverter.layerImages }
          : {}),
      });
    }
  }

  return { placedObjects, readySources };
}

async function getCachedSessionLayerImages(
  sessionId: string,
  overallUrl: string | null,
): Promise<LayerImagesResponse> {
  const cacheKey = `${sessionId}::${overallUrl ?? ""}`;
  const cached = sessionLayerImagesCache.get(cacheKey);
  if (cached) {
    return cached;
  }
  const response = await fetchLayerImages(sessionId);
  if (Array.isArray(response.layers) && response.layers.length > 0) {
    if (sessionLayerImagesCache.size >= SESSION_LAYER_CACHE_LIMIT) {
      const oldest = sessionLayerImagesCache.keys().next().value;
      if (oldest !== undefined) {
        sessionLayerImagesCache.delete(oldest);
      }
    }
    sessionLayerImagesCache.set(cacheKey, response);
  }
  return response;
}

function loadHtmlImage(url: string): Promise<HTMLImageElement | null> {
  return new Promise((resolve) => {
    const img = new Image();
    img.crossOrigin = "anonymous";
    img.onload = () => resolve(img);
    img.onerror = () => resolve(null);
    img.src = url;
  });
}

async function canvasToPreviewUrl(
  canvas: HTMLCanvasElement,
): Promise<{ url: string; isObjectUrl: boolean } | null> {
  if (typeof canvas.toBlob === "function" && typeof URL.createObjectURL === "function") {
    const blob = await new Promise<Blob | null>((resolve) => {
      try {
        canvas.toBlob((value) => resolve(value), "image/png");
      } catch {
        resolve(null);
      }
    });
    if (blob) {
      return { url: URL.createObjectURL(blob), isObjectUrl: true };
    }
  }
  try {
    const dataUrl = canvas.toDataURL("image/png");
    return dataUrl ? { url: dataUrl, isObjectUrl: false } : null;
  } catch {
    return null;
  }
}

export async function compositePlateCanvasImage(options: {
  plate: Pick<PlatePlan, "widthMm" | "heightMm">;
  items: readonly CompositePlateLayerItem[];
  imageCache: Map<string, HTMLImageElement | null>;
  maxDimension?: number;
}): Promise<{ url: string; isObjectUrl: boolean } | null> {
  if (typeof document === "undefined" || options.items.length === 0) {
    return null;
  }

  const { width, height } = computePlateCompositeDimensions(
    options.plate.widthMm,
    options.plate.heightMm,
    options.maxDimension ?? 1024,
  );
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  if (!ctx) {
    return null;
  }

  ctx.clearRect(0, 0, width, height);

  // Subtle build-plate perimeter frame so empty plate bounds are visible without
  // filling transparent regions or alpha holes with a fake filament color.
  ctx.save();
  ctx.strokeStyle = PLATE_PREVIEW_TOKENS.layerPerimeter;
  ctx.lineWidth = 1;
  ctx.strokeRect(0.5, 0.5, width - 1, height - 1);
  ctx.restore();

  let drewAny = false;
  for (const item of options.items) {
    let img = options.imageCache.get(item.imageUrl);
    if (img === undefined) {
      img = await loadHtmlImage(item.imageUrl);
      options.imageCache.set(item.imageUrl, img);
    }
    if (!img) {
      continue;
    }
    const placement = computePlateObjectCanvasPlacement(
      item.object.transform,
      options.plate,
      width,
      height,
    );
    ctx.save();
    ctx.translate(placement.cx, placement.cy);
    ctx.rotate(placement.rotationRad);
    ctx.drawImage(
      img,
      -placement.width / 2,
      -placement.height / 2,
      placement.width,
      placement.height,
    );
    ctx.restore();
    drewAny = true;
  }

  if (!drewAny) {
    return null;
  }

  return canvasToPreviewUrl(canvas);
}

export async function buildPlateLayerComposites(options: {
  plate: PlatePlan;
  totalPlacedObjects: number;
  readySources: readonly ResolvedPlateObjectPreviewSource[];
  sourceVersion: string;
  colorMode: string;
  structureMode: string;
  spacerThick: number;
  enableRelief: boolean;
  enableCloisonne: boolean;
  defaultLayerHeightMm: number;
  maxDimension?: number;
}): Promise<PlateLayerCompositeResult> {
  const createdObjectUrls: string[] = [];
  const imageCache = new Map<string, HTMLImageElement | null>();

  if (options.readySources.length === 0) {
    return {
      overallUrl: null,
      layers: [],
      layerHeightMm: options.defaultLayerHeightMm,
      totalPlacedObjects: options.totalPlacedObjects,
      readyObjectCount: 0,
      createdObjectUrls,
    };
  }

  // 1. Composite overall predicted-color image for the whole plate.
  const overallItems: CompositePlateLayerItem[] = [];
  for (const source of options.readySources) {
    if (source.overallUrl) {
      overallItems.push({ object: source.object, imageUrl: source.overallUrl });
    }
  }
  const overallRendered = await compositePlateCanvasImage({
    plate: options.plate,
    items: overallItems,
    imageCache,
    maxDimension: options.maxDimension,
  });
  if (overallRendered?.isObjectUrl) {
    createdObjectUrls.push(overallRendered.url);
  }

  // 2. Fetch (or reuse cached) per-object layer images in parallel.
  const perObjectLayers = await Promise.all(
    options.readySources.map(async (source) => {
      if (source.preloadedLayers && source.preloadedLayers.length > 0) {
        return {
          source,
          layers: source.preloadedLayers,
          layerHeightMm: source.layerHeightMm,
        };
      }
      try {
        const response = await getCachedSessionLayerImages(
          source.sessionId,
          source.overallUrl,
        );
        return {
          source,
          layers: response.layers ?? [],
          layerHeightMm:
            typeof response.layer_height_mm === "number" && response.layer_height_mm > 0
              ? response.layer_height_mm
              : source.layerHeightMm,
        };
      } catch {
        return {
          source,
          layers: [],
          layerHeightMm: source.layerHeightMm,
        };
      }
    }),
  );

  // 3. Group layer URLs by optical layer index across all ready objects.
  const itemsByLayerIndex = new Map<number, CompositePlateLayerItem[]>();
  let resolvedLayerHeightMm = options.defaultLayerHeightMm;
  for (const entry of perObjectLayers) {
    if (entry.layerHeightMm > 0) {
      resolvedLayerHeightMm = entry.layerHeightMm;
    }
    entry.layers.forEach((layer, fallbackIdx) => {
      const opticalIdx =
        typeof layer.layer_index === "number" && layer.layer_index >= 0
          ? layer.layer_index
          : fallbackIdx;
      const normalizedUrl = normalizeResourceUrl(layer.url);
      if (!normalizedUrl) {
        return;
      }
      const bucket = itemsByLayerIndex.get(opticalIdx) ?? [];
      bucket.push({ object: entry.source.object, imageUrl: normalizedUrl });
      itemsByLayerIndex.set(opticalIdx, bucket);
    });
  }

  const sortedLayerIndices = Array.from(itemsByLayerIndex.keys()).sort((a, b) => a - b);
  const opticalLayerCount =
    sortedLayerIndices.length > 0
      ? sortedLayerIndices[sortedLayerIndices.length - 1] + 1
      : 0;

  const effectiveFace = resolveEffectivePhysicalFace({
    sourceVersion: options.sourceVersion,
    colorMode: options.colorMode,
    structureMode: options.structureMode,
    enableRelief: options.enableRelief,
    enableCloisonne: options.enableCloisonne,
  });

  const plan =
    opticalLayerCount > 0
      ? buildOpticalLayerZMap({
          opticalLayerCount,
          opticalLayerHeightMm: resolvedLayerHeightMm,
          backingThicknessMm: options.spacerThick,
          face: effectiveFace,
          plateZBoundariesUm: options.plate.zBoundariesUm,
        })
      : null;

  const compositedLayers: LayerMaskViewerDialogLayer[] = [];
  for (const opticalIdx of sortedLayerIndices) {
    const items = itemsByLayerIndex.get(opticalIdx) ?? [];
    const rendered = await compositePlateCanvasImage({
      plate: options.plate,
      items,
      imageCache,
      maxDimension: options.maxDimension,
    });
    if (!rendered) {
      continue;
    }
    if (rendered.isObjectUrl) {
      createdObjectUrls.push(rendered.url);
    }
    const slices = plan?.opticalSlicesByMatrixIndex.get(opticalIdx);
    compositedLayers.push({
      layer_index: opticalIdx,
      name: `Layer ${opticalIdx + 1}`,
      url: rendered.url,
      zRangeLabel: formatOpticalSliceZSummary(slices),
      isViewingSurface: Boolean(slices?.some((slice) => slice.isViewingSurface)),
      isBuildPlate: Boolean(slices?.some((slice) => slice.isBuildPlate)),
    });
  }

  return {
    overallUrl: overallRendered?.url ?? null,
    layers: compositedLayers,
    layerHeightMm: resolvedLayerHeightMm,
    totalPlacedObjects: options.totalPlacedObjects,
    readyObjectCount: options.readySources.length,
    createdObjectUrls,
  };
}
