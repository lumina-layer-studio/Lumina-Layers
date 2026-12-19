export const WORKFLOW_PLAN_VERSION = 1 as const;
export const WORKFLOW_API_CAPABILITY = "workflow/1" as const;

export interface WorkflowPaletteSlot {
  readonly slotIndex: number;
  readonly materialId: string;
  readonly name: string;
  readonly hexColor: string;
}

export interface WorkshopFormSelection {
  formId: string;
  providerId: string;
  providerVersion: string;
  schemaVersion: number;
  params: Record<string, number | string | boolean>;
  managedAssetRefs: string[];
}

export interface WorkflowSnapshot {
  readonly revision: number;
  readonly hasImage: boolean;
  readonly sourceKind: "raster" | "svg" | "none";
  readonly targetWidthMm: number;
  readonly targetHeightMm: number;
  readonly faceOrientation: "down" | "up";
  readonly layerHeightMm: number;
  readonly paletteSlots: readonly WorkflowPaletteSlot[];
  readonly opticalModelVersion: string;
  readonly printerBedMm: { readonly width: number; readonly height: number };
  readonly activeForm: WorkshopFormSelection | null;
}

export interface WorkflowContentLayer {
  readonly layerId: string;
  readonly kind: "mask" | "overlay";
  readonly boundsMm: {
    readonly x: number;
    readonly y: number;
    readonly width: number;
    readonly height: number;
  };
  readonly opacity: number;
}

export interface WorkflowAssemblyPart {
  readonly partId: string;
  readonly kind: "box" | "frame_border" | "backplate" | "cylindrical_hole";
  readonly materialSlotIndex: number;
  readonly originMm: readonly [number, number, number];
  readonly sizeMm: readonly [number, number, number];
  readonly holeDiameterMm?: number;
  readonly holeCenterMm?: readonly [number, number];
  readonly holeAxis?: "z";
}

export interface WorkflowGenerationPlan {
  readonly planVersion: typeof WORKFLOW_PLAN_VERSION;
  readonly formId: string;
  readonly providerId: string;
  readonly providerVersion: string;
  readonly sourceRevision: number;
  readonly coordinateUnit: "mm";
  readonly positiveFace: "front" | "back";
  readonly contentLayers: readonly WorkflowContentLayer[];
  readonly parts: readonly WorkflowAssemblyPart[];
  readonly boundingBoxMm: {
    readonly width: number;
    readonly height: number;
    readonly depth: number;
  };
}

export interface WorkflowProvider {
  readonly id: string;
  readonly formId: string;
  readonly version: string;
  readonly schemaVersion: number;
  readonly defaultParams: Record<string, number | string | boolean>;
  generatePlan(
    snapshot: WorkflowSnapshot,
    params: Record<string, number | string | boolean>,
    signal: AbortSignal,
  ): Promise<WorkflowGenerationPlan> | WorkflowGenerationPlan;
}
