import type { ObjectConverterSettings, PlateConverterSettings } from "./converterSettings";

/** Persistent project data. Session IDs, requests and preview URLs live elsewhere. */
export type JsonValue = null | boolean | number | string | JsonValue[] | { [key: string]: JsonValue };

/** Viewport-only display preferences stored at plate scope; never sent to backend generation/export. */
export interface PlateViewDisplaySettings {
  /** Optional hex color (#rrggbb) for viewport background; null uses active theme default. */
  backgroundColor: string | null;
  /** Preview surface opacity in [0.1, 1.0]. */
  opacity: number;
}

/** Parameters defined at plate global scope that individual objects inherit by default and may override. */
export interface InheritableObjectSettings {
  modeling_mode: string;
  quantize_colors: number;
  quantize_colors_unlocked: boolean;
  enable_cleanup: boolean;
  hue_enable: boolean;
  use_lut_constrained: boolean;
  auto_dynamic_range: boolean;
  high_precision_3d_preview: boolean;
  chroma_gate: number;
  svg_pixels_per_mm: number;
  svg_hole_compensation_enabled: boolean;
  svg_hole_max_area_mm2: number;
  svg_hole_max_width_mm: number;
  enable_outline: boolean;
  outline_width: number;
}

export type InheritableParamKey = keyof InheritableObjectSettings;

export interface SourceAsset {
  id: string;
  sha256: string;
  filename: string;
  mimeType: string;
  byteLength: number;
  kind: "raster" | "svg";
  /** Pixel dimensions for raster; source viewport dimensions for SVG. */
  width: number;
  height: number;
  viewport?: { x: number; y: number; width: number; height: number };
}

export interface ObjectTransform {
  /** Plate coordinates in mm, origin bottom-left, anchor and rotation at object centre. */
  xMm: number;
  yMm: number;
  widthMm: number;
  heightMm: number;
  rotationDeg: number;
  lockAspectRatio: boolean;
}

export interface LocalColorEdit {
  id: string;
  enabled: boolean;
  sourceRevision: number;
  /** Persisted mask asset, never the current transient selection. */
  maskAssetId: string;
  coordinateSpace: "working-pixels" | "svg-source";
  constraint: { kind: "target"; hex: string } | { kind: "recipe"; recipeId: string };
}

export interface ObjectDocument {
  id: string;
  sourceId: string;
  name: string;
  placement: "plate" | "pending";
  transform: ObjectTransform;
  outline: { enabled: boolean; widthMm: number; throughBacking?: boolean; innerEnabled?: boolean; innerWidthMm?: number };
  workingImage: { assetId: string; revision: number };
  colorEdits: LocalColorEdit[];
  toolDrafts: Record<string, JsonValue>;
  /** Reference to the existing portable editor checkpoint asset. */
  editorCheckpointAssetId: string | null;
  converterSettings?: ObjectConverterSettings;
  /** Explicit per-object overrides over plate.globalObjectDefaults. Absent keys inherit global values. */
  parameterOverrides?: Partial<InheritableObjectSettings>;
}

export interface PlateMaterialSlot {
  id: string;
  directoryName?: string;
  profileId: string;
  profileVersion: string;
  opticalFingerprint?: string;
}

export interface PlatePlan {
  widthMm: number;
  heightMm: number;
  materialSlots: PlateMaterialSlot[];
  recipeLibraryVersion: string | null;
  /** Integer micrometres; empty means not configured, never exportable. */
  zBoundariesUm: number[];
  stackingDirection: "bottom-to-top" | "top-to-bottom";
  presets: { device: string | null; material: string | null; process: string | null };
  converterSettings?: PlateConverterSettings;
  /** Plate-level inheritable defaults applied to all objects unless overridden per-object. */
  globalObjectDefaults?: Partial<InheritableObjectSettings>;
  /** Global-only viewport display settings (background color, preview opacity). */
  viewDisplay?: PlateViewDisplaySettings;
}

export interface ProjectDocument {
  format: "samina-project";
  schemaVersion: 1;
  id: string;
  name: string;
  sources: SourceAsset[];
  objects: ObjectDocument[];
  plate: PlatePlan;
}

export interface ProjectHistory {
  past: ProjectDocument[];
  future: ProjectDocument[];
}

export type ObjectChanges = Partial<Pick<ObjectDocument,
  "name" | "placement" | "transform" | "outline" | "workingImage" |
  "colorEdits" | "toolDrafts" | "editorCheckpointAssetId" | "converterSettings" | "parameterOverrides"
>>;

export type ProjectCommand =
  | { type: "transaction"; commands: ProjectCommand[] }
  | { type: "import"; sources: SourceAsset[]; objects: ObjectDocument[] }
  | { type: "edit-object"; objectId: string; changes: ObjectChanges }
  | {
      type: "replace-object-source";
      objectId: string;
      source: SourceAsset;
      changes: ObjectChanges;
    }
  | { type: "duplicate"; objectId: string; newId: string }
  | { type: "delete"; objectId: string }
  | { type: "set-plate"; plate: PlatePlan }
  | { type: "rename"; name: string };

export interface TaskIdentity {
  projectId: string;
  objectId: string;
  /** Monotonic runtime generation, including undo/redo and project replacement. */
  generation: number;
  taskId: string;
}

export interface DerivedResult {
  status: "dirty" | "processing" | "ready" | "failed";
  task: TaskIdentity | null;
  /** Relative resource locations only; not authoritative persisted content. */
  artifacts: Record<string, string>;
  error: string | null;
}
