import { ColorMode, StructureMode } from "../api/types";
import { validateFlatPlateZBoundaries, type PlateZFace } from "./plateZPlan";

export type PhysicalStackSliceRole =
  | "optical"
  | "padding"
  | "air"
  | "backing"
  | "optical-top";

export interface PhysicalStackSlice {
  /** 1-based physical slice index from build plate (Z=0) upward. */
  physicalSliceIndex: number;
  /** 0-based index into Top2Bottom material_matrix / /layer-images (null for backing). */
  opticalLayerIndex: number | null;
  /** 1-based optical layer number from viewing surface (1 = viewing face; null for backing). */
  opticalLayerNumber: number | null;
  /** 0-based material palette channel index (-1 if air/unknown). */
  channelIdx: number;
  /** 1-based slicer extruder index (channelIdx + 1 when channelIdx >= 0, else null). */
  extruderIndex: number | null;
  role: PhysicalStackSliceRole;
  zStartUm: number;
  zEndUm: number;
  zStartMm: number;
  zEndMm: number;
  isViewingSurface: boolean;
  isBuildPlate: boolean;
}

export interface PhysicalStackPlan {
  face: PlateZFace;
  isExplicitZPlan: boolean;
  zBoundariesUm: number[];
  opticalLayerHeightUm: number;
  opticalLayerHeightMm: number;
  opticalLayerCount: number;
  actualOpticalLayerCount: number;
  paddingLayerCount: number;
  backingLayerCount: number;
  backingThicknessUm: number;
  backingThicknessMm: number;
  totalHeightUm: number;
  totalHeightMm: number;
  slices: PhysicalStackSlice[];
  /** Lookup from 0-based Top2Bottom optical matrix index -> physical slice(s). */
  opticalSlicesByMatrixIndex: Map<number, PhysicalStackSlice[]>;
}

export interface BuildPhysicalStackPlanInput {
  /** Full Top-to-Bottom physical optical stack (index 0 = viewing surface). */
  printRecipeTopToBottom: readonly number[];
  /** Effective non-padding optical layer count (defaults to printRecipeTopToBottom.length). */
  actualLayerCount?: number;
  /** Backing material 0-based channel index. */
  backingChannelIdx: number;
  /** Calibrated optical layer height in mm (e.g. 0.08, 0.10). */
  opticalLayerHeightMm: number;
  /** Requested backing thickness in mm (e.g. 0.60). */
  backingThicknessMm: number;
  /** Physical face orientation ("down" | "up" | "double"). */
  face: PlateZFace;
  /** Optional explicit locked plate Z boundaries in integer micrometres. */
  plateZBoundariesUm?: readonly number[] | null;
  /**
   * Whether negative channel indices (-1) represent physical air / empty slices
   * (e.g. 5-Color Extended base-1024 top air layer). Defaults to true.
   * Optical-only map helpers pass false when using -1 as an unknown channel placeholder.
   */
  treatNegativeAsAir?: boolean;
}

export interface PreviewArtifactOwnerScope {
  projectId: string | null;
  projectEpoch: number;
  objectId: string | null;
  workingImageRevision: number | null;
  plateZBoundariesUm: readonly number[];
}

export interface PreviewArtifactOwner extends PreviewArtifactOwnerScope {
  sessionId: string | null;
  editorContentRevision: number | null;
  contentRevision: number | null;
  previewBaseImageUrl: string | null;
  colorMode: string;
  structureMode: string;
  colorLayers: number;
  layerHeightMm: number;
  backingThicknessMm: number;
}

const OWNER_KEY_DELIMITER = "::owner:";

export function isBottomToTopLayerOrder(layerOrder: string | null | undefined): boolean {
  const normalized = (layerOrder ?? "").trim().toLowerCase();
  return normalized === "bottom2top" || normalized === "bottom-to-top";
}

export function normalizeRecipeToTopToBottom(
  recipe: readonly number[],
  layerOrder: string | null | undefined = "Top2Bottom",
): number[] {
  const copy = recipe.map((value) => Number(value));
  return isBottomToTopLayerOrder(layerOrder) ? copy.reverse() : copy;
}

export function resolveEffectivePhysicalFace(options: {
  sourceVersion?: string | null;
  colorMode: string;
  structureMode: string;
  enableRelief?: boolean;
  enableCloisonne?: boolean;
}): PlateZFace {
  const sourceVersion = String(options.sourceVersion ?? "").trim().toLowerCase();
  const colorMode = String(options.colorMode ?? "");
  const structureMode = String(options.structureMode ?? "");
  if (
    sourceVersion !== "material" &&
    (colorMode.includes("5-Color Extended") ||
      colorMode === ColorMode.FIVE_COLOR_EXT)
  ) {
    return "up";
  }
  if (options.enableCloisonne || options.enableRelief) {
    return "up";
  }
  if (
    structureMode === StructureMode.DOUBLE_SIDED ||
    structureMode.includes("Double") ||
    structureMode.includes("双面")
  ) {
    return "double";
  }
  return "down";
}

export function formatPhysicalMm(valueMm: number): string {
  if (!Number.isFinite(valueMm)) return "0.00";
  const um = Math.round(valueMm * 1000);
  const roundedMm = um / 1000;
  return um % 10 === 0 ? roundedMm.toFixed(2) : roundedMm.toFixed(3);
}

export function formatPhysicalZRange(startMm: number, endMm: number): string {
  return `${formatPhysicalMm(startMm)}–${formatPhysicalMm(endMm)} mm`;
}

function toSafeUm(valueMm: number, fallbackUm: number, allowZero: boolean): number {
  if (!Number.isFinite(valueMm)) return fallbackUm;
  const um = Math.round(valueMm * 1000);
  if (allowZero ? um < 0 : um <= 0) return fallbackUm;
  return um;
}

function toExtruderIndex(channelIdx: number): number | null {
  return Number.isInteger(channelIdx) && channelIdx >= 0 ? channelIdx + 1 : null;
}

/**
 * Exact integer half-to-even (banker's rounding) for numerator / denominator,
 * matching Python's `int(round(spacer_thick / layer_h))` used by backend Auto-Z
 * (`core/pipeline/s06_voxel_building.py`, `core/vector_engine.py`).
 */
function roundHalfToEvenQuotient(numerator: number, denominator: number): number {
  const quotient = Math.floor(numerator / denominator);
  const remainder = numerator % denominator;
  const twiceRemainder = remainder * 2;
  if (twiceRemainder < denominator) return quotient;
  if (twiceRemainder > denominator) return quotient + 1;
  return quotient % 2 === 0 ? quotient : quotient + 1;
}

export function quantizeAutoBackingThicknessUm(
  backingThicknessUm: number,
  opticalLayerHeightUm: number,
): { backingLayerCount: number; backingThicknessUm: number } {
  if (backingThicknessUm <= 0 || opticalLayerHeightUm <= 0) {
    return { backingLayerCount: 0, backingThicknessUm: 0 };
  }
  const backingLayerCount = Math.max(
    1,
    roundHalfToEvenQuotient(backingThicknessUm, opticalLayerHeightUm),
  );
  return {
    backingLayerCount,
    backingThicknessUm: backingLayerCount * opticalLayerHeightUm,
  };
}

function createSlice(params: {
  physicalSliceIndex: number;
  opticalLayerIndex: number | null;
  channelIdx: number;
  role: PhysicalStackSliceRole;
  zStartUm: number;
  zEndUm: number;
  isViewingSurface: boolean;
  isBuildPlate: boolean;
}): PhysicalStackSlice {
  return {
    physicalSliceIndex: params.physicalSliceIndex,
    opticalLayerIndex: params.opticalLayerIndex,
    opticalLayerNumber:
      params.opticalLayerIndex !== null ? params.opticalLayerIndex + 1 : null,
    channelIdx: params.channelIdx,
    extruderIndex: toExtruderIndex(params.channelIdx),
    role: params.role,
    zStartUm: params.zStartUm,
    zEndUm: params.zEndUm,
    zStartMm: params.zStartUm / 1000,
    zEndMm: params.zEndUm / 1000,
    isViewingSurface: params.isViewingSurface,
    isBuildPlate: params.isBuildPlate,
  };
}

/**
 * Build the exact physical Z-slice plan (Z=0 at build plate, ascending)
 * matching core/plate_z_plan.py, s06_voxel_building.py, and vector_engine.py.
 *
 * - face="down" (default single-sided 4-color/CMYK/Material Archive):
 *     Z = 0 .. N*h          : optical Top2Bottom (index 0 at Z=0 = viewing surface)
 *     Z = N*h .. N*h + B    : backing on top
 * - face="up" (5-Color Extended / Relief / Cloisonne):
 *     Z = 0 .. B            : backing at bottom
 *     Z = B .. B + N*h      : optical Bottom2Top (index N-1 near backing, index 0 at top)
 * - face="double" (Double-sided non-5-color):
 *     Z = 0 .. N*h          : bottom optical Top2Bottom (index 0 at Z=0)
 *     Z = N*h .. N*h + B    : middle backing
 *     Z = N*h+B .. 2N*h+B   : top optical Bottom2Top (index 0 at top)
 */
export function buildPhysicalStackPlan(
  input: BuildPhysicalStackPlanInput,
): PhysicalStackPlan {
  const opticalLayerCount = input.printRecipeTopToBottom.length;
  const opticalLayerHeightUm = toSafeUm(input.opticalLayerHeightMm, 80, false);
  const opticalLayerHeightMm = opticalLayerHeightUm / 1000;
  const backingThicknessUm = toSafeUm(input.backingThicknessMm, 0, true);
  const actualOpticalLayerCount =
    input.actualLayerCount !== undefined && Number.isFinite(input.actualLayerCount)
      ? Math.max(0, Math.min(opticalLayerCount, Math.round(input.actualLayerCount)))
      : opticalLayerCount;
  const paddingLayerCount = Math.max(0, opticalLayerCount - actualOpticalLayerCount);
  const face = input.face;
  const backingChannelIdx = input.backingChannelIdx;
  const treatNegativeAsAir = input.treatNegativeAsAir ?? true;

  let firstSolidOpticalIdx = 0;
  if (treatNegativeAsAir) {
    const found = input.printRecipeTopToBottom.findIndex((ch) => Number(ch) >= 0);
    firstSolidOpticalIdx = found >= 0 ? found : -1;
  }

  const resolveOpticalSliceProps = (
    opticalIdx: number,
    isTopFace: boolean,
  ): { channelIdx: number; role: PhysicalStackSliceRole; isViewingSurface: boolean } => {
    const channelIdx = input.printRecipeTopToBottom[opticalIdx] ?? -1;
    if (treatNegativeAsAir && channelIdx < 0) {
      return {
        channelIdx,
        role: "air",
        isViewingSurface: false,
      };
    }
    const role: PhysicalStackSliceRole =
      opticalIdx >= actualOpticalLayerCount
        ? "padding"
        : isTopFace
          ? "optical-top"
          : "optical";
    return {
      channelIdx,
      role,
      isViewingSurface: opticalIdx === firstSolidOpticalIdx,
    };
  };

  const rawExplicit =
    input.plateZBoundariesUm && input.plateZBoundariesUm.length >= 2
      ? Array.from(input.plateZBoundariesUm)
      : [];
  const explicitValid =
    rawExplicit.length >= 2 &&
    opticalLayerCount > 0 &&
    backingThicknessUm > 0 &&
    validateFlatPlateZBoundaries({
      boundariesUm: rawExplicit,
      opticalLayers: opticalLayerCount,
      opticalLayerHeightMm,
      backingThicknessMm: backingThicknessUm / 1000,
      face,
    }) === null;

  const slices: PhysicalStackSlice[] = [];
  const zBoundariesUm: number[] = [0];
  let backingLayerCount = 0;

  if (explicitValid) {
    const edges = rawExplicit;
    const totalCount = edges.length - 1;
    const backingStart = face === "up" ? 0 : opticalLayerCount;
    const backingEnd = face === "down" ? totalCount : totalCount - opticalLayerCount;
    backingLayerCount = Math.max(0, backingEnd - backingStart);
    zBoundariesUm.splice(0, zBoundariesUm.length, ...edges);

    for (let idx = 0; idx < totalCount; idx += 1) {
      const zStartUm = edges[idx];
      const zEndUm = edges[idx + 1];
      const isBuildPlate = idx === 0;
      if (idx >= backingStart && idx < backingEnd) {
        slices.push(
          createSlice({
            physicalSliceIndex: idx + 1,
            opticalLayerIndex: null,
            channelIdx: backingChannelIdx,
            role: "backing",
            zStartUm,
            zEndUm,
            isViewingSurface: false,
            isBuildPlate,
          }),
        );
        continue;
      }

      if (face === "down") {
        const opticalIdx = idx;
        const props = resolveOpticalSliceProps(opticalIdx, false);
        slices.push(
          createSlice({
            physicalSliceIndex: idx + 1,
            opticalLayerIndex: opticalIdx,
            channelIdx: props.channelIdx,
            role: props.role,
            zStartUm,
            zEndUm,
            isViewingSurface: props.isViewingSurface,
            isBuildPlate,
          }),
        );
      } else if (face === "up") {
        const offsetFromBacking = idx - backingEnd;
        const opticalIdx = opticalLayerCount - 1 - offsetFromBacking;
        const props = resolveOpticalSliceProps(opticalIdx, false);
        slices.push(
          createSlice({
            physicalSliceIndex: idx + 1,
            opticalLayerIndex: opticalIdx,
            channelIdx: props.channelIdx,
            role: props.role,
            zStartUm,
            zEndUm,
            isViewingSurface: props.isViewingSurface,
            isBuildPlate,
          }),
        );
      } else if (idx < backingStart) {
        const opticalIdx = idx;
        const props = resolveOpticalSliceProps(opticalIdx, false);
        slices.push(
          createSlice({
            physicalSliceIndex: idx + 1,
            opticalLayerIndex: opticalIdx,
            channelIdx: props.channelIdx,
            role: props.role,
            zStartUm,
            zEndUm,
            isViewingSurface: props.isViewingSurface,
            isBuildPlate,
          }),
        );
      } else {
        const offsetFromBacking = idx - backingEnd;
        const opticalIdx = opticalLayerCount - 1 - offsetFromBacking;
        const props = resolveOpticalSliceProps(opticalIdx, true);
        slices.push(
          createSlice({
            physicalSliceIndex: idx + 1,
            opticalLayerIndex: opticalIdx,
            channelIdx: props.channelIdx,
            role: props.role,
            zStartUm,
            zEndUm,
            isViewingSurface: props.isViewingSurface,
            isBuildPlate,
          }),
        );
      }
    }
  } else {
    let cursorUm = 0;
    const appendSlice = (
      opticalLayerIndex: number | null,
      channelIdx: number,
      role: PhysicalStackSliceRole,
      heightUm: number,
      isViewingSurface: boolean,
    ) => {
      if (heightUm <= 0) return;
      const zStartUm = cursorUm;
      const zEndUm = cursorUm + heightUm;
      cursorUm = zEndUm;
      zBoundariesUm.push(zEndUm);
      slices.push(
        createSlice({
          physicalSliceIndex: slices.length + 1,
          opticalLayerIndex,
          channelIdx,
          role,
          zStartUm,
          zEndUm,
          isViewingSurface,
          isBuildPlate: zStartUm === 0,
        }),
      );
    };

    const appendOpticalTop2Bottom = () => {
      for (let opticalIdx = 0; opticalIdx < opticalLayerCount; opticalIdx += 1) {
        const props = resolveOpticalSliceProps(opticalIdx, false);
        appendSlice(
          opticalIdx,
          props.channelIdx,
          props.role,
          opticalLayerHeightUm,
          props.isViewingSurface,
        );
      }
    };

    const appendOpticalBottom2Top = (isTopFace: boolean) => {
      for (let step = 0; step < opticalLayerCount; step += 1) {
        const opticalIdx = opticalLayerCount - 1 - step;
        const props = resolveOpticalSliceProps(opticalIdx, isTopFace);
        appendSlice(
          opticalIdx,
          props.channelIdx,
          props.role,
          opticalLayerHeightUm,
          props.isViewingSurface,
        );
      }
    };

    const appendBackingSlab = () => {
      if (backingThicknessUm <= 0) return;
      const quantized = quantizeAutoBackingThicknessUm(
        backingThicknessUm,
        opticalLayerHeightUm,
      );
      backingLayerCount = quantized.backingLayerCount;
      appendSlice(
        null,
        backingChannelIdx,
        "backing",
        quantized.backingThicknessUm,
        false,
      );
    };

    if (face === "up") {
      appendBackingSlab();
      appendOpticalBottom2Top(false);
    } else if (face === "double") {
      appendOpticalTop2Bottom();
      appendBackingSlab();
      appendOpticalBottom2Top(true);
    } else {
      appendOpticalTop2Bottom();
      appendBackingSlab();
    }
  }

  const opticalSlicesByMatrixIndex = new Map<number, PhysicalStackSlice[]>();
  for (const slice of slices) {
    if (slice.opticalLayerIndex === null) continue;
    const bucket = opticalSlicesByMatrixIndex.get(slice.opticalLayerIndex);
    if (bucket) {
      bucket.push(slice);
    } else {
      opticalSlicesByMatrixIndex.set(slice.opticalLayerIndex, [slice]);
    }
  }

  const totalHeightUm = zBoundariesUm[zBoundariesUm.length - 1] ?? 0;
  const resolvedBackingUm = slices
    .filter((slice) => slice.role === "backing")
    .reduce((acc, slice) => acc + (slice.zEndUm - slice.zStartUm), 0);

  return {
    face,
    isExplicitZPlan: explicitValid,
    zBoundariesUm,
    opticalLayerHeightUm,
    opticalLayerHeightMm,
    opticalLayerCount,
    actualOpticalLayerCount,
    paddingLayerCount,
    backingLayerCount,
    backingThicknessUm: resolvedBackingUm,
    backingThicknessMm: resolvedBackingUm / 1000,
    totalHeightUm,
    totalHeightMm: totalHeightUm / 1000,
    slices,
    opticalSlicesByMatrixIndex,
  };
}

/**
 * Convenience builder for optical-only surfaces (/layer-images, hover inspector,
 * layer-mask dialog) that know the optical layer count and plate Z settings
 * without a specific per-region recipe.
 */
export function buildOpticalLayerZMap(options: {
  opticalLayerCount: number;
  opticalLayerHeightMm: number;
  backingThicknessMm: number;
  face: PlateZFace;
  plateZBoundariesUm?: readonly number[] | null;
}): PhysicalStackPlan {
  const count = Math.max(0, Math.round(options.opticalLayerCount));
  return buildPhysicalStackPlan({
    printRecipeTopToBottom: Array.from({ length: count }, () => -1),
    backingChannelIdx: -1,
    opticalLayerHeightMm: options.opticalLayerHeightMm,
    backingThicknessMm: options.backingThicknessMm,
    face: options.face,
    plateZBoundariesUm: options.plateZBoundariesUm,
    treatNegativeAsAir: false,
  });
}

export function formatOpticalSliceZSummary(
  slices: readonly PhysicalStackSlice[] | undefined,
): string | null {
  if (!slices || slices.length === 0) return null;
  if (slices.length === 1) {
    return formatPhysicalZRange(slices[0].zStartMm, slices[0].zEndMm);
  }
  return slices
    .map((slice) => formatPhysicalZRange(slice.zStartMm, slice.zEndMm))
    .join(" / ");
}

export function serializePreviewArtifactOwnerKey(
  owner: PreviewArtifactOwner,
): string | null {
  if (!owner.sessionId) return null;
  const layerHeightUm = toSafeUm(owner.layerHeightMm, 80, false);
  const backingUm = toSafeUm(owner.backingThicknessMm, 0, true);
  return [
    owner.projectId ?? "",
    owner.projectEpoch,
    owner.objectId ?? "",
    owner.workingImageRevision ?? "",
    owner.sessionId,
    owner.editorContentRevision ?? "",
    owner.contentRevision ?? "",
    owner.previewBaseImageUrl ?? "",
    owner.colorMode,
    owner.structureMode,
    owner.colorLayers,
    layerHeightUm,
    backingUm,
    owner.plateZBoundariesUm.join(","),
  ].join("|");
}

export function buildOwnedLayerImagesKey(
  baseLayerKey: string | null,
  scope: PreviewArtifactOwnerScope,
): string | null {
  if (!baseLayerKey) return null;
  // Preserve backward compatibility for standalone converter unit tests where
  // no project object, explicit plate Z plan, or project replace has occurred.
  if (
    scope.objectId === null &&
    scope.plateZBoundariesUm.length === 0 &&
    scope.projectEpoch === 0
  ) {
    return baseLayerKey;
  }
  const ownerPart = [
    scope.projectId ?? "",
    scope.projectEpoch,
    scope.objectId ?? "",
    scope.workingImageRevision ?? "",
    scope.plateZBoundariesUm.join(","),
  ].join("|");
  return `${baseLayerKey}${OWNER_KEY_DELIMITER}${ownerPart}`;
}

export function stripLayerImagesOwnerSuffix(key: string | null): string | null {
  if (!key) return null;
  const idx = key.indexOf(OWNER_KEY_DELIMITER);
  return idx >= 0 ? key.slice(0, idx) : key;
}
