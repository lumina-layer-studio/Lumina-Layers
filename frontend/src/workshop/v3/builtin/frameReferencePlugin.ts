import type { V3PluginManifest, V3PluginModuleExports } from "../loader";
import {
  WORKFLOW_PLAN_VERSION,
  type WorkflowGenerationPlan,
  type WorkflowProvider,
  type WorkflowSnapshot,
} from "../workflowTypes";

export const BUILTIN_FRAME_PLUGIN_ID = "builtin.picture-frame";
export const BUILTIN_FRAME_FORM_ID = "builtin.picture-frame/mounted-frame";
export const BUILTIN_FRAME_PROVIDER_ID = "builtin.picture-frame/mounted-frame-v1";

export interface FrameFormParams {
  borderWidthMm: number;
  backplateThicknessMm: number;
  hangingHoleDiameterMm: number;
  frameSlotIndex: number;
}

export const DEFAULT_FRAME_PARAMS: FrameFormParams = {
  borderWidthMm: 8,
  backplateThicknessMm: 1.6,
  hangingHoleDiameterMm: 4,
  frameSlotIndex: 0,
};

export const BUILTIN_FRAME_MANIFEST: V3PluginManifest = {
  manifestVersion: 3,
  id: BUILTIN_FRAME_PLUGIN_ID,
  version: "1.0.0",
  entry: "index.js",
  nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
  requiredCapabilities: ["ui", "workflow/1"],
  source: "builtin",
};

function clampFinite(value: unknown, fallback: number, min: number, max: number): number {
  const n = typeof value === "number" ? value : Number(value);
  return Math.max(min, Math.min(max, Number.isFinite(n) ? n : fallback));
}

export function maxHangingHoleMm(borderWidthMm: number): number {
  // Leave 1 mm of material on each side of the centred hole.
  return Math.max(0, Math.min(10, borderWidthMm - 2));
}

export function buildPictureFramePlan(
  snapshot: WorkflowSnapshot,
  rawParams: Record<string, number | string | boolean>,
): WorkflowGenerationPlan {
  const borderWidthMm = clampFinite(rawParams.borderWidthMm, DEFAULT_FRAME_PARAMS.borderWidthMm, 2, 30);
  const backplateThicknessMm = clampFinite(
    rawParams.backplateThicknessMm,
    DEFAULT_FRAME_PARAMS.backplateThicknessMm,
    0.8,
    5,
  );
  const hangingHoleDiameterMm = clampFinite(
    rawParams.hangingHoleDiameterMm,
    DEFAULT_FRAME_PARAMS.hangingHoleDiameterMm,
    0,
    maxHangingHoleMm(borderWidthMm),
  );
  const frameSlotIndex = Math.max(
    0,
    Math.floor(clampFinite(rawParams.frameSlotIndex, DEFAULT_FRAME_PARAMS.frameSlotIndex, 0, 15)),
  );

  const artW = Math.max(1, snapshot.targetWidthMm);
  const artH = Math.max(1, snapshot.targetHeightMm);
  const outerW = Number((artW + borderWidthMm * 2).toFixed(4));
  const outerH = Number((artH + borderWidthMm * 2).toFixed(4));
  const frameDepth = Number((backplateThicknessMm + Math.max(1.2, snapshot.layerHeightMm * 6)).toFixed(4));

  const parts: WorkflowGenerationPlan["parts"][number][] = [
    // Continuous backplate behind artwork + border
    {
      partId: "frame.backplate",
      kind: "backplate",
      materialSlotIndex: frameSlotIndex,
      originMm: [-borderWidthMm, -borderWidthMm, 0],
      sizeMm: [outerW, outerH, backplateThicknessMm],
    },
    // Top border bar
    {
      partId: "frame.border.top",
      kind: "frame_border",
      materialSlotIndex: frameSlotIndex,
      originMm: [-borderWidthMm, artH, backplateThicknessMm],
      sizeMm: [outerW, borderWidthMm, frameDepth - backplateThicknessMm],
    },
    // Bottom border bar
    {
      partId: "frame.border.bottom",
      kind: "frame_border",
      materialSlotIndex: frameSlotIndex,
      originMm: [-borderWidthMm, -borderWidthMm, backplateThicknessMm],
      sizeMm: [outerW, borderWidthMm, frameDepth - backplateThicknessMm],
    },
    // Left border bar
    {
      partId: "frame.border.left",
      kind: "frame_border",
      materialSlotIndex: frameSlotIndex,
      originMm: [-borderWidthMm, 0, backplateThicknessMm],
      sizeMm: [borderWidthMm, artH, frameDepth - backplateThicknessMm],
    },
    // Right border bar
    {
      partId: "frame.border.right",
      kind: "frame_border",
      materialSlotIndex: frameSlotIndex,
      originMm: [artW, 0, backplateThicknessMm],
      sizeMm: [borderWidthMm, artH, frameDepth - backplateThicknessMm],
    },
  ];

  if (hangingHoleDiameterMm > 0) {
    parts.push({
      partId: "frame.hanging_hole",
      kind: "cylindrical_hole",
      materialSlotIndex: frameSlotIndex,
      originMm: [artW / 2, artH + borderWidthMm / 2, 0],
      sizeMm: [hangingHoleDiameterMm, hangingHoleDiameterMm, frameDepth],
      holeDiameterMm: hangingHoleDiameterMm,
      holeCenterMm: [Number((artW / 2).toFixed(4)), Number((artH + borderWidthMm / 2).toFixed(4))],
      holeAxis: "z",
    });
  }

  return {
    planVersion: WORKFLOW_PLAN_VERSION,
    formId: BUILTIN_FRAME_FORM_ID,
    providerId: BUILTIN_FRAME_PROVIDER_ID,
    providerVersion: BUILTIN_FRAME_MANIFEST.version,
    sourceRevision: snapshot.revision,
    coordinateUnit: "mm",
    positiveFace: snapshot.faceOrientation === "up" ? "front" : "back",
    contentLayers: [
      {
        layerId: "frame.artwork-aperture",
        kind: "mask",
        boundsMm: { x: 0, y: 0, width: artW, height: artH },
        opacity: 1,
      },
    ],
    parts,
    boundingBoxMm: {
      width: outerW,
      height: outerH,
      depth: frameDepth,
    },
  };
}

export const frameReferencePluginExports: V3PluginModuleExports = {
  activate(host) {
    host.ui.register({
      id: "mounted-frame",
      slot: "converter.form",
      title: "Mounted Picture Frame",
      titleByLocale: {
        zh: "装裱画框",
        en: "Mounted Picture Frame",
      },
      requiredCapabilities: ["ui", "workflow/1"],
      supportedInputs: ["raster", "svg"],
      paramsSchemaVersion: 1,
    });

    const provider: WorkflowProvider = {
      id: BUILTIN_FRAME_PROVIDER_ID,
      formId: BUILTIN_FRAME_FORM_ID,
      version: BUILTIN_FRAME_MANIFEST.version,
      schemaVersion: 1,
      defaultParams: { ...DEFAULT_FRAME_PARAMS },
      generatePlan(snapshot, params, signal) {
        if (signal.aborted) {
          throw new DOMException("Aborted", "AbortError");
        }
        return buildPictureFramePlan(snapshot, params);
      },
    };
    host.workflow?.registerProvider(BUILTIN_FRAME_PROVIDER_ID, provider);
  },
  dispose() {
    // All registrations are deterministically revoked by the host runtime.
  },
};
