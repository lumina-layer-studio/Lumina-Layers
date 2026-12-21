/**
 * Physical print-resolution estimation and pure-vector first-layer print simulation.
 * 实打喷嘴分辨率物理估算与纯矢量首层模拟打印。
 *
 * Pipeline: palette snap -> isotropic morphology -> marching squares ->
 * RDP + Taubin -> cubic Bezier Path2D fills. Visual preview only; never
 * modifies source images, exported meshes, or SVG output.
 */

export type DetailRetentionLevel = "high" | "medium" | "low";

export type SmallFormatReasonCode =
  | "none"
  | "already_vector"
  | "small_format_prefer_vector";

export interface SmallFormatRecommendation {
  is_small_format: boolean;
  should_recommend_vector: boolean;
  supports_both_modes: boolean;
  recommended_mode: "vector";
  suggest_finer_nozzle: boolean;
  suggested_nozzle_mm: number;
  reason_code: SmallFormatReasonCode;
}

export interface PrintResolutionEstimate {
  nozzle_size_mm: number;
  target_width_mm: number;
  target_height_mm: number;
  modeling_mode: string;
  arachne_enabled: boolean;
  first_layer_line_width_mm: number;
  arachne_min_bead_width_mm: number;
  min_feature_size_pct: number;
  min_bead_width_pct: number;
  effective_min_feature_mm: number;
  effective_min_dot_mm: number;
  isolated_dot_survival_mm: number;
  printable_grid_px: [number, number];
  nominal_bead_grid_px: [number, number];
  detail_retention_level: DetailRetentionLevel;
  recommendation: SmallFormatRecommendation;
}

export interface PrintResolutionInput {
  nozzleSizeMm?: number | string | null;
  targetWidthMm?: number | null;
  targetHeightMm?: number | null;
  modelingMode?: string | null;
  arachneEnabled?: boolean;
  firstLayerLineWidthMm?: number | null;
  minFeatureSizePct?: number | null;
  minBeadWidthPct?: number | null;
}

export interface PrintProcessMetadata {
  wall_generator?: "arachne" | "classic" | string | null;
  initial_layer_line_width_mm?: number | null;
  min_feature_size_pct?: number | null;
  min_bead_width_pct?: number | null;
}

export interface ResolvedPrintPreviewProcess {
  arachneEnabled: boolean;
  firstLayerLineWidthMm: number | null;
  minFeatureSizePct: number;
  minBeadWidthPct: number;
  source: "default" | "template";
  wallGenerator: "arachne" | "classic";
}

export interface PrintSimulationOptions extends PrintResolutionInput {
  paletteHexes?: ReadonlyArray<string> | null;
}

export interface PrintSimulationLayer {
  colorHex: string;
  rgb: readonly [number, number, number];
  ringsMm: readonly Float32Array[];
  path2d: Path2D | null;
  isBaseFill: boolean;
}

export interface PrintSimulationPlan {
  widthMm: number;
  heightMm: number;
  estimate: PrintResolutionEstimate;
  footprintRingsMm: readonly Float32Array[];
  footprintPath2d: Path2D | null;
  layers: readonly PrintSimulationLayer[];
}

export interface RenderPrintSimulationOptions {
  destX: number;
  destY: number;
  destWidth: number;
  destHeight: number;
}

export const SUPPORTED_PREVIEW_NOZZLE_SIZES_MM = [0.2, 0.4] as const;

const ARACHNE_FINE_LINE_NOZZLE_RATIO = 0.6;
const ARACHNE_MIN_SURVIVAL_LINE_NOZZLE_RATIO = 0.25;
const ARACHNE_ISOLATED_DOT_SURVIVAL_NOZZLE_RATIO = 0.55;
export const DEFAULT_MIN_FEATURE_SIZE_PCT = 25;
export const DEFAULT_MIN_BEAD_WIDTH_PCT = 85;

export const SMALL_FORMAT_MAX_EDGE_THRESHOLD_MM = 60.0;
export const SMALL_FORMAT_MIN_FEATURE_UNITS_THRESHOLD = 180;

const SIM_TARGET_PX_PER_MM_04 = 20.0;
const SIM_TARGET_PX_PER_MM_02 = 24.0;
const SIM_MIN_WORK_EDGE_PX = 280;
const SIM_MAX_WORK_EDGE_PX = 840;

const EDT_INF = 1e12;

function round3(value: number): number {
  return Math.round(value * 1000) / 1000;
}

function rgbToHexStr(r: number, g: number, b: number): string {
  const hr = Math.max(0, Math.min(255, r | 0)).toString(16).padStart(2, "0");
  const hg = Math.max(0, Math.min(255, g | 0)).toString(16).padStart(2, "0");
  const hb = Math.max(0, Math.min(255, b | 0)).toString(16).padStart(2, "0");
  return `#${hr}${hg}${hb}`;
}

export function normalizeNozzleSizeMm(
  nozzleSize: number | string | null | undefined,
): number {
  if (nozzleSize === null || nozzleSize === undefined) {
    return 0.4;
  }
  let parsed: number;
  if (typeof nozzleSize === "string") {
    const cleaned = nozzleSize.trim().toLowerCase().replace(/mm$/i, "").trim();
    if (!cleaned) return 0.4;
    parsed = Number(cleaned);
  } else {
    parsed = Number(nozzleSize);
  }
  if (!Number.isFinite(parsed) || parsed <= 0) {
    return 0.4;
  }
  return round3(Math.min(2.0, Math.max(0.1, parsed)));
}

export function defaultFirstLayerLineWidthMm(nozzleSizeMm: number): number {
  const nozzle = normalizeNozzleSizeMm(nozzleSizeMm);
  if (nozzle <= 0.21) return 0.22;
  if (nozzle <= 0.26) return 0.27;
  if (nozzle <= 0.42) return 0.42;
  if (nozzle <= 0.62) return 0.62;
  if (nozzle <= 0.82) return 0.84;
  return round3(nozzle * 1.05);
}

export function normalizeModelingModeName(
  modelingMode: string | null | undefined,
): string {
  const text = String(modelingMode ?? "high-fidelity").trim().toLowerCase();
  if (
    text === "vector" ||
    text === "high-fidelity" ||
    text === "pixel" ||
    text === "color-card"
  ) {
    return text;
  }
  return "high-fidelity";
}

function normalizeProcessPct(
  value: number | null | undefined,
  fallback: number,
  minimum: number,
  maximum: number,
): number {
  const parsed = Number(value);
  if (!Number.isFinite(parsed) || parsed <= 0) return fallback;
  const pct = parsed <= 1 ? parsed * 100 : parsed;
  return round3(Math.min(maximum, Math.max(minimum, pct)));
}

export function resolvePrintPreviewProcess(
  printProcess?: PrintProcessMetadata | null,
): ResolvedPrintPreviewProcess {
  if (!printProcess) {
    return {
      arachneEnabled: true,
      firstLayerLineWidthMm: null,
      minFeatureSizePct: DEFAULT_MIN_FEATURE_SIZE_PCT,
      minBeadWidthPct: DEFAULT_MIN_BEAD_WIDTH_PCT,
      source: "default",
      wallGenerator: "arachne",
    };
  }
  const wallGenerator =
    String(printProcess.wall_generator ?? "arachne").trim().toLowerCase() ===
    "classic"
      ? "classic"
      : "arachne";
  const lineW = Number(printProcess.initial_layer_line_width_mm);
  return {
    arachneEnabled: wallGenerator !== "classic",
    firstLayerLineWidthMm:
      Number.isFinite(lineW) && lineW > 0 ? lineW : null,
    minFeatureSizePct: normalizeProcessPct(
      printProcess.min_feature_size_pct,
      DEFAULT_MIN_FEATURE_SIZE_PCT,
      5,
      100,
    ),
    minBeadWidthPct: normalizeProcessPct(
      printProcess.min_bead_width_pct,
      DEFAULT_MIN_BEAD_WIDTH_PCT,
      10,
      100,
    ),
    source: "template",
    wallGenerator,
  };
}

export function estimatePrintResolution(
  input: PrintResolutionInput = {},
): PrintResolutionEstimate {
  const nozzle = normalizeNozzleSizeMm(input.nozzleSizeMm);
  const rawWidth = Number(input.targetWidthMm);
  const widthMm =
    Number.isFinite(rawWidth) && rawWidth > 0 ? rawWidth : 60.0;
  const rawHeight =
    input.targetHeightMm === null || input.targetHeightMm === undefined
      ? widthMm
      : Number(input.targetHeightMm);
  const heightMm =
    Number.isFinite(rawHeight) && rawHeight > 0 ? rawHeight : widthMm;
  const mode = normalizeModelingModeName(input.modelingMode);

  const nominalLineW = defaultFirstLayerLineWidthMm(nozzle);
  const customLineW = Number(input.firstLayerLineWidthMm);
  const lineW =
    input.firstLayerLineWidthMm !== null &&
    input.firstLayerLineWidthMm !== undefined &&
    Number.isFinite(customLineW) &&
    customLineW > 0
      ? round3(Math.min(nozzle * 2.0, Math.max(nozzle * 0.75, customLineW)))
      : nominalLineW;

  const lineScale = lineW / Math.max(nominalLineW, 1e-6);
  const arachne = input.arachneEnabled ?? true;
  const featurePct = normalizeProcessPct(
    input.minFeatureSizePct,
    DEFAULT_MIN_FEATURE_SIZE_PCT,
    5,
    100,
  );
  const beadPct = normalizeProcessPct(
    input.minBeadWidthPct,
    DEFAULT_MIN_BEAD_WIDTH_PCT,
    10,
    100,
  );
  const featureScale = featurePct / DEFAULT_MIN_FEATURE_SIZE_PCT;

  let minBeadMm: number;
  let effectiveMinFeature: number;
  let dotSurvivalMm: number;
  const effectiveMinDot = round3(lineW);

  if (arachne) {
    minBeadMm = round3((beadPct / 100) * lineW);
    effectiveMinFeature = round3(
      Math.max(
        0.04,
        ARACHNE_FINE_LINE_NOZZLE_RATIO * nozzle * lineScale * featureScale,
      ),
    );
    dotSurvivalMm = round3(
      Math.max(
        0.06,
        ARACHNE_ISOLATED_DOT_SURVIVAL_NOZZLE_RATIO *
          nozzle *
          lineScale *
          featureScale,
      ),
    );
  } else {
    minBeadMm = round3(lineW);
    effectiveMinFeature = round3(lineW);
    dotSurvivalMm = round3(nozzle);
  }

  if (mode === "pixel") {
    effectiveMinFeature = round3(Math.max(effectiveMinFeature, lineW));
  }

  const gridW = Math.max(
    1,
    Math.round(widthMm / Math.max(effectiveMinFeature, 1e-6)),
  );
  const gridH = Math.max(
    1,
    Math.round(heightMm / Math.max(effectiveMinFeature, 1e-6)),
  );
  const beadW = Math.max(1, Math.round(widthMm / Math.max(lineW, 1e-6)));
  const beadH = Math.max(1, Math.round(heightMm / Math.max(lineW, 1e-6)));

  const modeFactor =
    mode === "vector" ? 1.15 : mode === "pixel" ? 0.88 : 1.0;
  const effectiveSpanUnits = Math.min(gridW, gridH) * modeFactor;
  let retention: DetailRetentionLevel;
  if (effectiveSpanUnits >= 300.0) {
    retention = "high";
  } else if (effectiveSpanUnits >= 185.0) {
    retention = "medium";
  } else {
    retention = "low";
  }

  const maxEdgeMm = Math.max(widthMm, heightMm);
  const minFeatureUnits = Math.min(gridW, gridH);
  const isSmall =
    maxEdgeMm <= SMALL_FORMAT_MAX_EDGE_THRESHOLD_MM ||
    gridW < SMALL_FORMAT_MIN_FEATURE_UNITS_THRESHOLD ||
    minFeatureUnits < SMALL_FORMAT_MIN_FEATURE_UNITS_THRESHOLD;

  let recommendation: SmallFormatRecommendation;
  if (!isSmall || mode === "color-card") {
    recommendation = {
      is_small_format: Boolean(isSmall && mode !== "color-card"),
      should_recommend_vector: false,
      supports_both_modes: true,
      recommended_mode: "vector",
      suggest_finer_nozzle: false,
      suggested_nozzle_mm: 0.2,
      reason_code: "none",
    };
  } else if (mode === "vector") {
    recommendation = {
      is_small_format: true,
      should_recommend_vector: false,
      supports_both_modes: true,
      recommended_mode: "vector",
      suggest_finer_nozzle: nozzle > 0.25,
      suggested_nozzle_mm: 0.2,
      reason_code: "already_vector",
    };
  } else {
    recommendation = {
      is_small_format: true,
      should_recommend_vector: true,
      supports_both_modes: true,
      recommended_mode: "vector",
      suggest_finer_nozzle: nozzle > 0.25,
      suggested_nozzle_mm: 0.2,
      reason_code: "small_format_prefer_vector",
    };
  }

  return {
    nozzle_size_mm: nozzle,
    target_width_mm: round3(widthMm),
    target_height_mm: round3(heightMm),
    modeling_mode: mode,
    arachne_enabled: arachne,
    first_layer_line_width_mm: lineW,
    arachne_min_bead_width_mm: minBeadMm,
    min_feature_size_pct: featurePct,
    min_bead_width_pct: beadPct,
    effective_min_feature_mm: effectiveMinFeature,
    effective_min_dot_mm: effectiveMinDot,
    isolated_dot_survival_mm: dotSurvivalMm,
    printable_grid_px: [gridW, gridH],
    nominal_bead_grid_px: [beadW, beadH],
    detail_retention_level: retention,
    recommendation,
  };
}

/**
 * Exact O(W*H) 2D Euclidean Distance Transform to zero pixels (`mask[i] === 0`),
 * matching `cv2.distanceTransform(mask, DIST_L2)` and optionally returning the
 * flat pixel index of the nearest zero seed (`nearestSeed`).
 */
function edtDistanceToZero(
  mask: Uint8Array,
  width: number,
  height: number,
  withNearestSeed = false,
): { dist: Float32Array; nearestSeed: Int32Array | null } {
  const n = width * height;
  const dist = new Float32Array(n);
  const nearestSeed = withNearestSeed ? new Int32Array(n) : null;
  if (n === 0) return { dist, nearestSeed };

  const dCol = new Float32Array(n);
  const yCol = withNearestSeed ? new Int32Array(n) : null;

  // Pass 1: exact 1D vertical squared distance via 2-pass linear column scan
  for (let x = 0; x < width; x += 1) {
    let bestY = -1;
    for (let y = 0; y < height; y += 1) {
      const idx = y * width + x;
      if (mask[idx] === 0) {
        bestY = y;
        dCol[idx] = 0;
        if (yCol) yCol[idx] = y;
      } else if (bestY >= 0) {
        const dy = y - bestY;
        dCol[idx] = dy * dy;
        if (yCol) yCol[idx] = bestY;
      } else {
        dCol[idx] = EDT_INF;
        if (yCol) yCol[idx] = -1;
      }
    }
    bestY = -1;
    for (let y = height - 1; y >= 0; y -= 1) {
      const idx = y * width + x;
      if (mask[idx] === 0) {
        bestY = y;
      } else if (bestY >= 0) {
        const dy = bestY - y;
        const cand = dy * dy;
        if (cand < dCol[idx]) {
          dCol[idx] = cand;
          if (yCol) yCol[idx] = bestY;
        }
      }
    }
  }

  // Pass 2: Felzenszwalb & Huttenlocher lower parabolic envelope along rows
  const v = new Int32Array(width);
  const z = new Float32Array(width + 1);

  for (let y = 0; y < height; y += 1) {
    const rowBase = y * width;
    let k = -1;

    for (let q = 0; q < width; q += 1) {
      const fq = dCol[rowBase + q];
      if (fq >= EDT_INF) continue;
      if (k < 0) {
        k = 0;
        v[0] = q;
        z[0] = -EDT_INF;
        z[1] = EDT_INF;
        continue;
      }
      let vk = v[k];
      let s =
        (fq + q * q - (dCol[rowBase + vk] + vk * vk)) / (2 * (q - vk));
      while (k > 0 && s <= z[k]) {
        k -= 1;
        vk = v[k];
        s =
          (fq + q * q - (dCol[rowBase + vk] + vk * vk)) / (2 * (q - vk));
      }
      k += 1;
      v[k] = q;
      z[k] = s;
      z[k + 1] = EDT_INF;
    }

    if (k < 0) {
      for (let x = 0; x < width; x += 1) {
        dist[rowBase + x] = 1e6;
        if (nearestSeed) nearestSeed[rowBase + x] = -1;
      }
      continue;
    }

    let envIdx = 0;
    for (let x = 0; x < width; x += 1) {
      while (z[envIdx + 1] < x) {
        envIdx += 1;
      }
      const bestQ = v[envIdx];
      const dx = x - bestQ;
      const dSq = dx * dx + dCol[rowBase + bestQ];
      const outIdx = rowBase + x;
      dist[outIdx] = dSq > 0 ? Math.sqrt(dSq) : 0;
      if (nearestSeed && yCol) {
        const bestRow = yCol[rowBase + bestQ];
        nearestSeed[outIdx] = bestRow >= 0 ? bestRow * width + bestQ : -1;
      }
    }
  }

  return { dist, nearestSeed };
}

function buildGaussianKernel1D(sigma: number): Float32Array {
  const s = Math.max(0.25, sigma);
  const half = Math.max(1, Math.ceil(s * 2.5));
  const size = half * 2 + 1;
  const kernel = new Float32Array(size);
  const denom = 2 * s * s;
  let sum = 0;
  for (let i = -half; i <= half; i += 1) {
    const w = Math.exp(-(i * i) / denom);
    kernel[i + half] = w;
    sum += w;
  }
  for (let i = 0; i < size; i += 1) {
    kernel[i] /= sum;
  }
  return kernel;
}

function gaussianBlurScalar(
  src: Float32Array,
  width: number,
  height: number,
  sigma: number,
): Float32Array {
  if (sigma <= 0.05) return new Float32Array(src);
  const kernel = buildGaussianKernel1D(sigma);
  const half = (kernel.length - 1) >> 1;
  const tmp = new Float32Array(width * height);
  const out = new Float32Array(width * height);

  for (let y = 0; y < height; y += 1) {
    const rowBase = y * width;
    for (let x = 0; x < width; x += 1) {
      let acc = 0;
      for (let k = -half; k <= half; k += 1) {
        const sx = Math.min(width - 1, Math.max(0, x + k));
        acc += src[rowBase + sx] * kernel[k + half];
      }
      tmp[rowBase + x] = acc;
    }
  }

  for (let y = 0; y < height; y += 1) {
    for (let x = 0; x < width; x += 1) {
      let acc = 0;
      for (let k = -half; k <= half; k += 1) {
        const sy = Math.min(height - 1, Math.max(0, y + k));
        acc += tmp[sy * width + x] * kernel[k + half];
      }
      out[y * width + x] = acc;
    }
  }
  return out;
}

function boxMinMax5x5(
  src: Float32Array,
  width: number,
  height: number,
): { minArr: Float32Array; maxArr: Float32Array } {
  const n = width * height;
  const tmpMin = new Float32Array(n);
  const tmpMax = new Float32Array(n);
  const minArr = new Float32Array(n);
  const maxArr = new Float32Array(n);

  for (let y = 0; y < height; y += 1) {
    const row = y * width;
    for (let x = 0; x < width; x += 1) {
      let lo = 1e9;
      let hi = -1e9;
      const x0 = Math.max(0, x - 2);
      const x1 = Math.min(width - 1, x + 2);
      for (let xx = x0; xx <= x1; xx += 1) {
        const v = src[row + xx];
        if (v < lo) lo = v;
        if (v > hi) hi = v;
      }
      tmpMin[row + x] = lo;
      tmpMax[row + x] = hi;
    }
  }

  for (let y = 0; y < height; y += 1) {
    const y0 = Math.max(0, y - 2);
    const y1 = Math.min(height - 1, y + 2);
    const row = y * width;
    for (let x = 0; x < width; x += 1) {
      let lo = 1e9;
      let hi = -1e9;
      for (let yy = y0; yy <= y1; yy += 1) {
        const vLo = tmpMin[yy * width + x];
        const vHi = tmpMax[yy * width + x];
        if (vLo < lo) lo = vLo;
        if (vHi > hi) hi = vHi;
      }
      minArr[row + x] = lo;
      maxArr[row + x] = hi;
    }
  }

  return { minArr, maxArr };
}

function parsePaletteHexes(
  paletteHexes?: ReadonlyArray<string> | null,
): Array<readonly [number, number, number]> | null {
  if (!paletteHexes || paletteHexes.length === 0) return null;
  const parsed: Array<readonly [number, number, number]> = [];
  const seen = new Set<number>();
  for (const raw of paletteHexes) {
    const cleaned = String(raw ?? "").trim().replace(/^#/, "");
    if (!/^[0-9a-fA-F]{6}$/.test(cleaned)) continue;
    const r = Number.parseInt(cleaned.slice(0, 2), 16);
    const g = Number.parseInt(cleaned.slice(2, 4), 16);
    const b = Number.parseInt(cleaned.slice(4, 6), 16);
    const key = (r << 16) | (g << 8) | b;
    if (!seen.has(key)) {
      seen.add(key);
      parsed.push([r, g, b]);
    }
  }
  return parsed.length > 0 ? parsed : null;
}

function resampleRgbaToWork(
  srcRgba: Uint8ClampedArray | Uint8Array,
  srcW: number,
  srcH: number,
  workW: number,
  workH: number,
  nearestRgb: boolean,
): { rgb: Uint8Array; alpha: Uint8Array } {
  const pixelCount = workW * workH;
  const rgb = new Uint8Array(pixelCount * 3);
  const alpha = new Uint8Array(pixelCount);

  if (srcW === workW && srcH === workH) {
    for (let i = 0; i < pixelCount; i += 1) {
      const i4 = i * 4;
      const i3 = i * 3;
      rgb[i3] = srcRgba[i4];
      rgb[i3 + 1] = srcRgba[i4 + 1];
      rgb[i3 + 2] = srcRgba[i4 + 2];
      alpha[i] = srcRgba[i4 + 3];
    }
    return { rgb, alpha };
  }

  const scaleX = srcW / workW;
  const scaleY = srcH / workH;

  if (nearestRgb) {
    for (let y = 0; y < workH; y += 1) {
      const sy = Math.min(srcH - 1, Math.floor((y + 0.5) * scaleY));
      for (let x = 0; x < workW; x += 1) {
        const sx = Math.min(srcW - 1, Math.floor((x + 0.5) * scaleX));
        const s4 = (sy * srcW + sx) * 4;
        const idx = y * workW + x;
        const d3 = idx * 3;
        rgb[d3] = srcRgba[s4];
        rgb[d3 + 1] = srcRgba[s4 + 1];
        rgb[d3 + 2] = srcRgba[s4 + 2];
        alpha[idx] = srcRgba[s4 + 3];
      }
    }
    return { rgb, alpha };
  }

  if (srcW < workW || srcH < workH) {
    for (let y = 0; y < workH; y += 1) {
      const fy = (y + 0.5) * scaleY - 0.5;
      const y0 = Math.max(0, Math.min(srcH - 1, Math.floor(fy)));
      const y1 = Math.max(0, Math.min(srcH - 1, y0 + 1));
      const wy = Math.max(0, Math.min(1, fy - y0));
      for (let x = 0; x < workW; x += 1) {
        const fx = (x + 0.5) * scaleX - 0.5;
        const x0 = Math.max(0, Math.min(srcW - 1, Math.floor(fx)));
        const x1 = Math.max(0, Math.min(srcW - 1, x0 + 1));
        const wx = Math.max(0, Math.min(1, fx - x0));

        const w00 = (1 - wx) * (1 - wy);
        const w01 = wx * (1 - wy);
        const w10 = (1 - wx) * wy;
        const w11 = wx * wy;

        const i00 = (y0 * srcW + x0) * 4;
        const i01 = (y0 * srcW + x1) * 4;
        const i10 = (y1 * srcW + x0) * 4;
        const i11 = (y1 * srcW + x1) * 4;

        const a00 = srcRgba[i00 + 3] * w00;
        const a01 = srcRgba[i01 + 3] * w01;
        const a10 = srcRgba[i10 + 3] * w10;
        const a11 = srcRgba[i11 + 3] * w11;
        const aSum = a00 + a01 + a10 + a11;

        const idx = y * workW + x;
        const d3 = idx * 3;
        if (aSum > 1e-4) {
          const invA = 1 / aSum;
          rgb[d3] = Math.round((srcRgba[i00] * a00 + srcRgba[i01] * a01 + srcRgba[i10] * a10 + srcRgba[i11] * a11) * invA);
          rgb[d3 + 1] = Math.round((srcRgba[i00 + 1] * a00 + srcRgba[i01 + 1] * a01 + srcRgba[i10 + 1] * a10 + srcRgba[i11 + 1] * a11) * invA);
          rgb[d3 + 2] = Math.round((srcRgba[i00 + 2] * a00 + srcRgba[i01 + 2] * a01 + srcRgba[i10 + 2] * a10 + srcRgba[i11 + 2] * a11) * invA);
        }
        alpha[idx] = Math.round(aSum);
      }
    }
    return { rgb, alpha };
  }

  for (let y = 0; y < workH; y += 1) {
    const sy0 = Math.floor(y * scaleY);
    const sy1 = Math.min(srcH, Math.max(sy0 + 1, Math.ceil((y + 1) * scaleY)));
    for (let x = 0; x < workW; x += 1) {
      const sx0 = Math.floor(x * scaleX);
      const sx1 = Math.min(srcW, Math.max(sx0 + 1, Math.ceil((x + 1) * scaleX)));
      let rAcc = 0;
      let gAcc = 0;
      let bAcc = 0;
      let aAcc = 0;
      let aWeight = 0;
      let count = 0;
      for (let sy = sy0; sy < sy1; sy += 1) {
        const sRow = sy * srcW;
        for (let sx = sx0; sx < sx1; sx += 1) {
          const s4 = (sRow + sx) * 4;
          const sa = srcRgba[s4 + 3];
          if (sa > 0) {
            rAcc += srcRgba[s4] * sa;
            gAcc += srcRgba[s4 + 1] * sa;
            bAcc += srcRgba[s4 + 2] * sa;
            aWeight += sa;
          }
          aAcc += sa;
          count += 1;
        }
      }
      const inv = 1 / Math.max(1, count);
      const idx = y * workW + x;
      const d3 = idx * 3;
      if (aWeight > 0) {
        const invW = 1 / aWeight;
        rgb[d3] = Math.round(rAcc * invW);
        rgb[d3 + 1] = Math.round(gAcc * invW);
        rgb[d3 + 2] = Math.round(bAcc * invW);
      } else {
        rgb[d3] = 0;
        rgb[d3 + 1] = 0;
        rgb[d3 + 2] = 0;
      }
      alpha[idx] = Math.round(aAcc * inv);
    }
  }
  return { rgb, alpha };
}
function erodeRgbMin(
  srcRgba: Uint8ClampedArray | Uint8Array,
  srcW: number,
  srcH: number,
  kernel: number,
): Uint8Array {
  const out = new Uint8Array(srcW * srcH * 3);
  const radius = Math.max(0, kernel - 1);
  for (let y = 0; y < srcH; y += 1) {
    const y0 = Math.max(0, y - radius);
    const y1 = Math.min(srcH - 1, y + radius);
    for (let x = 0; x < srcW; x += 1) {
      const x0 = Math.max(0, x - radius);
      const x1 = Math.min(srcW - 1, x + radius);
      let minR = 255;
      let minG = 255;
      let minB = 255;
      for (let sy = y0; sy <= y1; sy += 1) {
        const row = sy * srcW;
        for (let sx = x0; sx <= x1; sx += 1) {
          const s4 = (row + sx) * 4;
          if (srcRgba[s4 + 3] < 128) continue;
          if (srcRgba[s4] < minR) minR = srcRgba[s4];
          if (srcRgba[s4 + 1] < minG) minG = srcRgba[s4 + 1];
          if (srcRgba[s4 + 2] < minB) minB = srcRgba[s4 + 2];
        }
      }
      const d3 = (y * srcW + x) * 3;
      out[d3] = minR;
      out[d3 + 1] = minG;
      out[d3 + 2] = minB;
    }
  }
  return out;
}

function areaResampleRgb(
  srcRgb: Uint8Array,
  srcW: number,
  srcH: number,
  workW: number,
  workH: number,
): Uint8Array {
  const out = new Uint8Array(workW * workH * 3);
  const scaleX = srcW / workW;
  const scaleY = srcH / workH;
  for (let y = 0; y < workH; y += 1) {
    const sy0 = Math.floor(y * scaleY);
    const sy1 = Math.min(srcH, Math.max(sy0 + 1, Math.ceil((y + 1) * scaleY)));
    for (let x = 0; x < workW; x += 1) {
      const sx0 = Math.floor(x * scaleX);
      const sx1 = Math.min(srcW, Math.max(sx0 + 1, Math.ceil((x + 1) * scaleX)));
      let rAcc = 0;
      let gAcc = 0;
      let bAcc = 0;
      let count = 0;
      for (let sy = sy0; sy < sy1; sy += 1) {
        const row = sy * srcW;
        for (let sx = sx0; sx < sx1; sx += 1) {
          const s3 = (row + sx) * 3;
          rAcc += srcRgb[s3];
          gAcc += srcRgb[s3 + 1];
          bAcc += srcRgb[s3 + 2];
          count += 1;
        }
      }
      const inv = 1 / Math.max(1, count);
      const d3 = (y * workW + x) * 3;
      out[d3] = Math.round(rAcc * inv);
      out[d3 + 1] = Math.round(gAcc * inv);
      out[d3 + 2] = Math.round(bAcc * inv);
    }
  }
  return out;
}

function preserveThinDarkLineart(
  srcRgba: Uint8ClampedArray | Uint8Array,
  srcW: number,
  srcH: number,
  workRgb: Uint8Array,
  workW: number,
  workH: number,
): Uint8Array {
  const kernel = Math.max(2, Math.min(5, Math.round(0.62 * (srcW / workW))));
  const eroded = erodeRgbMin(srcRgba, srcW, srcH, kernel);
  const workDark = areaResampleRgb(eroded, srcW, srcH, workW, workH);
  const lum = new Float32Array(workW * workH);
  const darkLum = new Float32Array(workW * workH);
  for (let i = 0; i < workW * workH; i += 1) {
    const i3 = i * 3;
    lum[i] =
      0.299 * workRgb[i3] + 0.587 * workRgb[i3 + 1] + 0.114 * workRgb[i3 + 2];
    darkLum[i] =
      0.299 * workDark[i3] +
      0.587 * workDark[i3 + 1] +
      0.114 * workDark[i3 + 2];
  }
  const out = workRgb.slice();
  for (let y = 0; y < workH; y += 1) {
    const y0 = Math.max(0, y - 2);
    const y1 = Math.min(workH - 1, y + 2);
    for (let x = 0; x < workW; x += 1) {
      const x0 = Math.max(0, x - 2);
      const x1 = Math.min(workW - 1, x + 2);
      let localHi = -1e9;
      for (let ny = y0; ny <= y1; ny += 1) {
        const row = ny * workW;
        for (let nx = x0; nx <= x1; nx += 1) {
          if (lum[row + nx] > localHi) localHi = lum[row + nx];
        }
      }
      const idx = y * workW + x;
      const dLum = darkLum[idx];
      const wLum = lum[idx];
      if (
        localHi - dLum > 65.0 &&
        dLum < 92.0 &&
        wLum - dLum > 18.0 &&
        wLum < localHi - 0.22 * (localHi - dLum)
      ) {
        const i3 = idx * 3;
        out[i3] = workDark[i3];
        out[i3 + 1] = workDark[i3 + 1];
        out[i3 + 2] = workDark[i3 + 2];
      }
    }
  }
  return out;
}

function isSourceDiscreteColorImage(
  srcRgba: Uint8ClampedArray | Uint8Array,
  srcW: number,
  srcH: number,
): boolean {
  const stepX = Math.max(1, Math.floor(srcW / 120));
  const stepY = Math.max(1, Math.floor(srcH / 120));
  const seen = new Set<number>();
  for (let y = 0; y < srcH; y += stepY) {
    const row = y * srcW;
    for (let x = 0; x < srcW; x += stepX) {
      const i4 = (row + x) * 4;
      if (srcRgba[i4 + 3] < 128) continue;
      const packed =
        (srcRgba[i4] << 16) | (srcRgba[i4 + 1] << 8) | srcRgba[i4 + 2];
      seen.add(packed);
      if (seen.size > 24) return false;
    }
  }
  return true;
}

function segmentCleanColorLabels(
  workRgb: Uint8Array,
  workAlpha: Uint8Array,
  width: number,
  height: number,
  explicitPalette: Array<readonly [number, number, number]> | null,
  maxAutoColors = 16,
): {
  labels: Int32Array;
  palette: Array<readonly [number, number, number]>;
} {
  const n = width * height;
  const labels = new Int32Array(n).fill(-1);
  const opaque = new Uint8Array(n);
  const lum = new Float32Array(n);
  let opaqueCount = 0;

  for (let i = 0; i < n; i += 1) {
    const i3 = i * 3;
    lum[i] =
      0.299 * workRgb[i3] + 0.587 * workRgb[i3 + 1] + 0.114 * workRgb[i3 + 2];
    if (workAlpha[i] >= 128) {
      opaque[i] = 1;
      opaqueCount += 1;
    }
  }
  if (opaqueCount === 0) {
    return { labels, palette: [] };
  }

  const lumForMin = new Float32Array(n);
  const lumForMax = new Float32Array(n);
  let hasFullAlpha = false;
  for (let i = 0; i < n; i += 1) {
    if (opaque[i]) {
      lumForMin[i] = lum[i];
      lumForMax[i] = lum[i];
      if (workAlpha[i] >= 245) hasFullAlpha = true;
    } else {
      lumForMin[i] = 255;
      lumForMax[i] = 0;
    }
  }
  const lumMin = boxMinMax5x5(lumForMin, width, height).minArr;
  const lumMax = boxMinMax5x5(lumForMax, width, height).maxArr;
  const isSteepMid = new Uint8Array(n);
  const isAaFringe = new Uint8Array(n);
  const coreMask = new Uint8Array(n);
  let coreCount = 0;

  for (let i = 0; i < n; i += 1) {
    if (!opaque[i]) continue;
    if (hasFullAlpha && workAlpha[i] < 245) {
      isAaFringe[i] = 1;
      continue;
    }
    const span = lumMax[i] - lumMin[i];
    if (
      span > 28.0 &&
      lum[i] > lumMin[i] + 0.18 * span &&
      lum[i] < lumMax[i] - 0.18 * span
    ) {
      isSteepMid[i] = 1;
    } else {
      coreMask[i] = 1;
      coreCount += 1;
    }
  }
  if (coreCount === 0) {
    coreMask.set(opaque);
    isSteepMid.fill(0);
    isAaFringe.fill(0);
    coreCount = opaqueCount;
  }

  let palette: Array<readonly [number, number, number]> = [];

  if (explicitPalette && explicitPalette.length > 0) {
    palette = [...explicitPalette];
  } else {
    const exactCounts = new Map<number, number>();
    let exceededExact = false;
    for (let i = 0; i < n; i += 1) {
      if (!coreMask[i]) continue;
      const i3 = i * 3;
      const packed =
        (workRgb[i3] << 16) | (workRgb[i3 + 1] << 8) | workRgb[i3 + 2];
      const prev = exactCounts.get(packed) ?? 0;
      if (prev === 0 && exactCounts.size >= 21) {
        exceededExact = true;
        break;
      }
      exactCounts.set(packed, prev + 1);
    }

    if (!exceededExact && exactCounts.size <= 20) {
      const minKeep = Math.max(1, Math.floor(coreCount * 0.0001));
      for (const [packed, cnt] of exactCounts.entries()) {
        if (cnt >= minKeep) {
          palette.push([(packed >> 16) & 255, (packed >> 8) & 255, packed & 255]);
        }
      }
      if (palette.length === 0) {
        for (const packed of exactCounts.keys()) {
          palette.push([(packed >> 16) & 255, (packed >> 8) & 255, packed & 255]);
        }
      }
      isSteepMid.fill(0);
      coreMask.set(opaque);
    } else {
      // Fast O(N) 15-bit RGB histogram (32768 buckets)
      const histCounts = new Int32Array(32768);
      const sumR = new Float64Array(32768);
      const sumG = new Float64Array(32768);
      const sumB = new Float64Array(32768);

      for (let i = 0; i < n; i += 1) {
        if (!coreMask[i]) continue;
        const i3 = i * 3;
        const r = workRgb[i3];
        const g = workRgb[i3 + 1];
        const b = workRgb[i3 + 2];
        const q = ((r >> 3) << 10) | ((g >> 3) << 5) | (b >> 3);
        histCounts[q] += 1;
        sumR[q] += r;
        sumG[q] += g;
        sumB[q] += b;
      }

      const activeBins: number[] = [];
      for (let q = 0; q < 32768; q += 1) {
        if (histCounts[q] > 0) activeBins.push(q);
      }
      activeBins.sort((a, b) => histCounts[b] - histCounts[a]);

      const chosen: Array<[number, number, number]> = [];
      const minDistSq = 30.0 * 30.0;
      const darkDistSq = 95.0 * 95.0;
      const darkNeutralDistSq = 165.0 * 165.0;
      const rareDistSq = 52.0 * 52.0;
      const rareThresh = Math.max(8, Math.floor(coreCount * 0.0025));

      for (let bi = 0; bi < activeBins.length; bi += 1) {
        const q = activeBins[bi];
        const cnt = histCounts[q];
        const cr = sumR[q] / cnt;
        const cg = sumG[q] / cnt;
        const cb = sumB[q] / cnt;
        const candLum = 0.299 * cr + 0.587 * cg + 0.114 * cb;
        const candSpan = Math.max(cr, cg, cb) - Math.min(cr, cg, cb);
        const isDarkNeutral = candLum < 108.0 && candSpan < 36.0;

        let ok = true;
        for (let pi = 0; pi < chosen.length; pi += 1) {
          const [pr, pg, pb] = chosen[pi];
          const prevLum = 0.299 * pr + 0.587 * pg + 0.114 * pb;
          const prevSpan = Math.max(pr, pg, pb) - Math.min(pr, pg, pb);
          let reqSq: number;
          if (isDarkNeutral && prevLum < 108.0 && prevSpan < 36.0) {
            reqSq = darkNeutralDistSq;
          } else if (candLum < 78.0 && prevLum < 78.0) {
            reqSq = darkDistSq;
          } else if (cnt < rareThresh) {
            reqSq = rareDistSq;
          } else {
            reqSq = minDistSq;
          }
          const dr = cr - pr;
          const dg = cg - pg;
          const db = cb - pb;
          const chromaSq =
            dr * dr +
            dg * dg +
            db * db +
            0.7 * ((dr - db) * (dr - db) + (dg - db) * (dg - db));
          if (chromaSq < reqSq) {
            ok = false;
            break;
          }
        }
        if (ok) {
          chosen.push([cr, cg, cb]);
          if (chosen.length >= maxAutoColors) break;
        }
      }

      palette = chosen.map(([r, g, b]) => [
        Math.max(0, Math.min(255, Math.round(r))),
        Math.max(0, Math.min(255, Math.round(g))),
        Math.max(0, Math.min(255, Math.round(b))),
      ]);
    }
  }

  const pLen = palette.length;
  if (pLen === 0) return { labels, palette };

  for (let i = 0; i < n; i += 1) {
    if (!opaque[i]) continue;
    const i3 = i * 3;
    const r = workRgb[i3];
    const g = workRgb[i3 + 1];
    const b = workRgb[i3 + 2];
    let bestC = 0;
    let bestD = 1e12;
    for (let c = 0; c < pLen; c += 1) {
      const palC = palette[c];
      const dr = r - palC[0];
      const dg = g - palC[1];
      const db = b - palC[2];
      const d =
        dr * dr +
        dg * dg +
        db * db +
        0.7 * ((dr - db) * (dr - db) + (dg - db) * (dg - db));
      if (d < bestD) {
        bestD = d;
        bestC = c;
      }
    }
    labels[i] = bestC;
  }

  if (pLen > 4) {
    let anySteep = false;
    for (let i = 0; i < n; i += 1) {
      if (isSteepMid[i]) {
        anySteep = true;
        break;
      }
    }
    if (anySteep) {
      for (let py = 0; py < height; py += 1) {
        const row = py * width;
        const y0 = Math.max(0, py - 2);
        const y1 = Math.min(height - 1, py + 2);
        for (let px = 0; px < width; px += 1) {
          const i = row + px;
          if (!isSteepMid[i]) continue;
          const span = lumMax[i] - lumMin[i];
          const preferLow = lum[i] - lumMin[i] < 0.54 * span;
          const x0 = Math.max(0, px - 2);
          const x1 = Math.min(width - 1, px + 2);
          let bestLbl = -1;
          let bestLum = preferLow ? 1e9 : -1e9;
          for (let ny = y0; ny <= y1; ny += 1) {
            const nRow = ny * width;
            for (let nx = x0; nx <= x1; nx += 1) {
              const ni = nRow + nx;
              if (!coreMask[ni] || labels[ni] < 0) continue;
              const nl = lum[ni];
              if (preferLow ? nl < bestLum : nl > bestLum) {
                bestLum = nl;
                bestLbl = labels[ni];
              }
            }
          }
          if (bestLbl >= 0) {
            labels[i] = bestLbl;
          }
        }
      }
    }
  }

  let anyAaFringe = false;
  for (let i = 0; i < n; i += 1) {
    if (isAaFringe[i]) {
      anyAaFringe = true;
      break;
    }
  }
  if (anyAaFringe) {
    const invCoreSeed = new Uint8Array(n).fill(1);
    let hasCoreSeed = false;
    for (let i = 0; i < n; i += 1) {
      if (coreMask[i] && labels[i] >= 0) {
        invCoreSeed[i] = 0;
        hasCoreSeed = true;
      }
    }
    if (hasCoreSeed) {
      const coreNearest = edtDistanceToZero(invCoreSeed, width, height, true).nearestSeed;
      if (coreNearest) {
        for (let i = 0; i < n; i += 1) {
          if (!isAaFringe[i]) continue;
          const seedIdx = coreNearest[i];
          if (seedIdx >= 0 && labels[seedIdx] >= 0) {
            labels[i] = labels[seedIdx];
          }
        }
      }
    }
  }

  return { labels, palette };
}

function absorbUnprintableMicroComponents(
  labels: Int32Array,
  numColors: number,
  width: number,
  height: number,
  mmPerPx: number,
  est: PrintResolutionEstimate,
): Int32Array {
  const n = width * height;
  const out = new Int32Array(labels);
  const lineW = est.first_layer_line_width_mm;
  const useArachne = est.arachne_enabled && est.modeling_mode !== "pixel";
  const featureScale = est.min_feature_size_pct / DEFAULT_MIN_FEATURE_SIZE_PCT;
  const minLineMm = useArachne
    ? Math.max(
        0.04,
        ARACHNE_MIN_SURVIVAL_LINE_NOZZLE_RATIO *
          est.nozzle_size_mm *
          featureScale,
      )
    : 0.9 * lineW;
  const minSpanMm = useArachne ? 0.52 * lineW : 0;
  const dotSurvMm = est.arachne_enabled ? est.isolated_dot_survival_mm : lineW;
  const minDotAreaMm2 = 0.52 * Math.PI * (0.5 * dotSurvMm) ** 2;
  const mm2PerPx = mmPerPx * mmPerPx;

  const dropUnion = new Uint8Array(n);
  const mask = new Uint8Array(n);
  const visited = new Uint8Array(n);
  const queue = new Int32Array(n);
  const compPixels = new Int32Array(n);

  for (let cid = 0; cid < numColors; cid += 1) {
    let any = false;
    for (let i = 0; i < n; i += 1) {
      const m = out[i] === cid ? 1 : 0;
      mask[i] = m;
      if (m) any = true;
    }
    if (!any) continue;

    const { dist: edtAll } = edtDistanceToZero(mask, width, height, false);
    visited.fill(0);

    for (let start = 0; start < n; start += 1) {
      if (!mask[start] || visited[start]) continue;
      let head = 0;
      let tail = 0;
      queue[tail] = start;
      tail += 1;
      visited[start] = 1;

      let minX = start % width;
      let maxX = minX;
      let minY = (start - minX) / width;
      let maxY = minY;
      let maxEdt = 0;
      let count = 0;

      while (head < tail) {
        const idx = queue[head];
        head += 1;
        compPixels[count] = idx;
        count += 1;

        const d = edtAll[idx];
        if (d > maxEdt) maxEdt = d;
        const cx = idx % width;
        const cy = (idx - cx) / width;
        if (cx < minX) minX = cx;
        if (cx > maxX) maxX = cx;
        if (cy < minY) minY = cy;
        if (cy > maxY) maxY = cy;

        const y0 = Math.max(0, cy - 1);
        const y1 = Math.min(height - 1, cy + 1);
        const x0 = Math.max(0, cx - 1);
        const x1 = Math.min(width - 1, cx + 1);
        for (let ny = y0; ny <= y1; ny += 1) {
          const row = ny * width;
          for (let nx = x0; nx <= x1; nx += 1) {
            const nIdx = row + nx;
            if (mask[nIdx] && !visited[nIdx]) {
              visited[nIdx] = 1;
              queue[tail] = nIdx;
              tail += 1;
            }
          }
        }
      }

      const maxThickMm = Math.max(0, 2.0 * maxEdt - 0.35) * mmPerPx;
      const areaMm2 = count * mm2PerPx;
      const spanMm =
        Math.hypot(maxX - minX + 1, maxY - minY + 1) * mmPerPx;

      const survives = useArachne
        ? (maxThickMm >= minLineMm && spanMm >= minSpanMm) ||
          (maxThickMm >= 0.88 * dotSurvMm && areaMm2 >= minDotAreaMm2)
        : maxThickMm >= 0.88 * lineW && areaMm2 >= 0.5 * lineW * lineW;

      if (!survives) {
        for (let k = 0; k < count; k += 1) {
          dropUnion[compPixels[k]] = 1;
        }
      }
    }
  }

  let anyDrop = false;
  let anySurviving = false;
  const invSurvivingSeed = new Uint8Array(n).fill(1);
  for (let i = 0; i < n; i += 1) {
    if (dropUnion[i]) {
      anyDrop = true;
    } else if (out[i] >= 0) {
      invSurvivingSeed[i] = 0;
      anySurviving = true;
    }
  }

  if (anyDrop && anySurviving) {
    const { nearestSeed } = edtDistanceToZero(
      invSurvivingSeed,
      width,
      height,
      true,
    );
    if (nearestSeed) {
      for (let i = 0; i < n; i += 1) {
        if (!dropUnion[i]) continue;
        const sIdx = nearestSeed[i];
        if (sIdx >= 0 && out[sIdx] >= 0) {
          out[i] = out[sIdx];
        }
      }
    }
  }

  return out;
}
const MS_TABLE: ReadonlyArray<ReadonlyArray<readonly [number, number]>> = [
  [],
  [[3, 0]],
  [[0, 1]],
  [[3, 1]],
  [[1, 2]],
  [
    [3, 2],
    [1, 0],
  ],
  [[0, 2]],
  [[3, 2]],
  [[2, 3]],
  [[2, 0]],
  [
    [0, 3],
    [2, 1],
  ],
  [[2, 1]],
  [[1, 3]],
  [[1, 0]],
  [[0, 3]],
  [],
];
const MS_SADDLE_ALT_5: ReadonlyArray<readonly [number, number]> = [
  [3, 0],
  [1, 2],
];
const MS_SADDLE_ALT_10: ReadonlyArray<readonly [number, number]> = [
  [0, 1],
  [2, 3],
];

function marchingSquaresClosedRings(
  field: Float32Array,
  bw: number,
  bh: number,
  iso: number,
  offsetXPx: number,
  offsetYPx: number,
  mmPerPx: number,
): Float32Array[] {
  if (bh < 2 || bw < 2) return [];

  const hOffset = bh * bw;
  const edgeX = new Map<number, number>();
  const edgeY = new Map<number, number>();
  const nextEdge = new Map<number, number>();
  const prevEdge = new Map<number, number>();

  const interpT = (va: number, vb: number): number => {
    const denom = vb - va;
    if (Math.abs(denom) < 1e-9) return 0.5;
    const t = (iso - va) / denom;
    return t < 0 ? 0 : t > 1 ? 1 : t;
  };

  const ensureEdge = (
    gy: number,
    gx: number,
    edgeLocal: number,
    v00: number,
    v01: number,
    v11: number,
    v10: number,
  ): number => {
    if (edgeLocal === 0) {
      const eid = gy * bw + gx;
      if (!edgeX.has(eid)) {
        edgeX.set(eid, gx + interpT(v00, v01));
        edgeY.set(eid, gy);
      }
      return eid;
    }
    if (edgeLocal === 1) {
      const eid = hOffset + gy * bw + (gx + 1);
      if (!edgeX.has(eid)) {
        edgeX.set(eid, gx + 1);
        edgeY.set(eid, gy + interpT(v01, v11));
      }
      return eid;
    }
    if (edgeLocal === 2) {
      const eid = (gy + 1) * bw + gx;
      if (!edgeX.has(eid)) {
        edgeX.set(eid, gx + interpT(v10, v11));
        edgeY.set(eid, gy + 1);
      }
      return eid;
    }
    const eid = hOffset + gy * bw + gx;
    if (!edgeX.has(eid)) {
      edgeX.set(eid, gx);
      edgeY.set(eid, gy + interpT(v00, v10));
    }
    return eid;
  };

  for (let gy = 0; gy < bh - 1; gy += 1) {
    const r0 = gy * bw;
    const r1 = (gy + 1) * bw;
    for (let gx = 0; gx < bw - 1; gx += 1) {
      const v00 = field[r0 + gx];
      const v01 = field[r0 + gx + 1];
      const v11 = field[r1 + gx + 1];
      const v10 = field[r1 + gx];
      const code =
        (v00 >= iso ? 1 : 0) |
        (v01 >= iso ? 2 : 0) |
        (v11 >= iso ? 4 : 0) |
        (v10 >= iso ? 8 : 0);
      if (code === 0 || code === 15) continue;

      let segs: ReadonlyArray<readonly [number, number]>;
      if (code === 5) {
        segs =
          0.25 * (v00 + v01 + v11 + v10) >= iso ? MS_TABLE[5] : MS_SADDLE_ALT_5;
      } else if (code === 10) {
        segs =
          0.25 * (v00 + v01 + v11 + v10) >= iso
            ? MS_TABLE[10]
            : MS_SADDLE_ALT_10;
      } else {
        segs = MS_TABLE[code];
      }

      for (let s = 0; s < segs.length; s += 1) {
        const [eStart, eEnd] = segs[s];
        const u = ensureEdge(gy, gx, eStart, v00, v01, v11, v10);
        const v = ensureEdge(gy, gx, eEnd, v00, v01, v11, v10);
        nextEdge.set(u, v);
        prevEdge.set(v, u);
      }
    }
  }

  if (nextEdge.size === 0) return [];

  const visited = new Set<number>();
  const rings: Float32Array[] = [];

  for (const startU of nextEdge.keys()) {
    if (visited.has(startU)) continue;
    let head = startU;
    while (prevEdge.has(head)) {
      const p = prevEdge.get(head)!;
      if (visited.has(p)) break;
      head = p;
      if (head === startU) break;
    }

    const coords: number[] = [];
    let curr: number | undefined = head;
    while (curr !== undefined && !visited.has(curr)) {
      visited.add(curr);
      const px = edgeX.get(curr)!;
      const py = edgeY.get(curr)!;
      coords.push(
        (px + offsetXPx + 0.5) * mmPerPx,
        (py + offsetYPx + 0.5) * mmPerPx,
      );
      curr = nextEdge.get(curr);
    }

    if (coords.length >= 8) {
      rings.push(new Float32Array(coords));
    }
  }

  return rings;
}

function taubinSmoothClosed(
  ringMm: Float32Array,
  iterations = 4,
  lam = 0.35,
  mu = -0.363,
): Float32Array {
  const nPts = ringMm.length >> 1;
  if (nPts < 5 || iterations <= 0) return ringMm;
  const cur = new Float32Array(ringMm);
  const nxt = new Float32Array(ringMm.length);

  const stepPass = (src: Float32Array, dst: Float32Array, weight: number) => {
    for (let i = 0; i < nPts; i += 1) {
      const prev = ((i - 1 + nPts) % nPts) * 2;
      const idx = i * 2;
      const next = ((i + 1) % nPts) * 2;
      const mx = 0.5 * (src[prev] + src[next]);
      const my = 0.5 * (src[prev + 1] + src[next + 1]);
      dst[idx] = src[idx] + weight * (mx - src[idx]);
      dst[idx + 1] = src[idx + 1] + weight * (my - src[idx + 1]);
    }
  };

  for (let it = 0; it < iterations; it += 1) {
    stepPass(cur, nxt, lam);
    stepPass(nxt, cur, mu);
  }
  return cur;
}
function rdpSimplifyOpenRange(
  pts: Float32Array,
  startIdx: number,
  endIdx: number,
  epsSq: number,
  keep: Uint8Array,
): void {
  if (endIdx <= startIdx + 1) return;
  const ax = pts[startIdx * 2];
  const ay = pts[startIdx * 2 + 1];
  const bx = pts[endIdx * 2];
  const by = pts[endIdx * 2 + 1];
  const dx = bx - ax;
  const dy = by - ay;
  const lenSq = dx * dx + dy * dy;

  let maxDistSq = -1;
  let splitIdx = -1;
  for (let i = startIdx + 1; i < endIdx; i += 1) {
    const px = pts[i * 2];
    const py = pts[i * 2 + 1];
    let dSq: number;
    if (lenSq < 1e-12) {
      dSq = (px - ax) * (px - ax) + (py - ay) * (py - ay);
    } else {
      const t = Math.max(
        0,
        Math.min(1, ((px - ax) * dx + (py - ay) * dy) / lenSq),
      );
      const qx = ax + t * dx;
      const qy = ay + t * dy;
      dSq = (px - qx) * (px - qx) + (py - qy) * (py - qy);
    }
    if (dSq > maxDistSq) {
      maxDistSq = dSq;
      splitIdx = i;
    }
  }

  if (maxDistSq > epsSq && splitIdx >= 0) {
    keep[splitIdx] = 1;
    rdpSimplifyOpenRange(pts, startIdx, splitIdx, epsSq, keep);
    rdpSimplifyOpenRange(pts, splitIdx, endIdx, epsSq, keep);
  }
}

function simplifyClosedRing(ringMm: Float32Array, epsMm: number): Float32Array {
  const nPts = ringMm.length >> 1;
  if (nPts <= 8 || epsMm <= 0) return ringMm;
  const mid = nPts >> 1;
  const keep = new Uint8Array(nPts);
  keep[0] = 1;
  keep[mid] = 1;
  const epsSq = epsMm * epsMm;
  rdpSimplifyOpenRange(ringMm, 0, mid, epsSq, keep);
  rdpSimplifyOpenRange(ringMm, mid, nPts - 1, epsSq, keep);
  keep[nPts - 1] = 1;

  let keptCount = 0;
  for (let i = 0; i < nPts; i += 1) {
    if (keep[i]) keptCount += 1;
  }
  if (keptCount < 6) return ringMm;

  const out = new Float32Array(keptCount * 2);
  let ptr = 0;
  for (let i = 0; i < nPts; i += 1) {
    if (keep[i]) {
      out[ptr] = ringMm[i * 2];
      out[ptr + 1] = ringMm[i * 2 + 1];
      ptr += 2;
    }
  }
  return out;
}
/**
 * Convert a closed polyline ring [x0, y0, x1, y1, ...] into corner-preserving
 * C1 cubic Bezier control points (6 floats per segment: c1x, c1y, c2x, c2y, x2, y2).
 */
function ringToCubicBezierSegments(ringMm: Float32Array): Float32Array {
  const n = ringMm.length >> 1;
  if (n < 3) return new Float32Array(0);
  const ux = new Float64Array(n);
  const uy = new Float64Array(n);
  const lens = new Float64Array(n);
  for (let i = 0; i < n; i += 1) {
    const j = (i + 1) % n;
    const dx = ringMm[j * 2] - ringMm[i * 2];
    const dy = ringMm[j * 2 + 1] - ringMm[i * 2 + 1];
    const len = Math.hypot(dx, dy);
    lens[i] = len;
    if (len > 1e-9) {
      ux[i] = dx / len;
      uy[i] = dy / len;
    }
  }
  const tx = new Float64Array(n);
  const ty = new Float64Array(n);
  const smooth = new Float64Array(n);
  for (let i = 0; i < n; i += 1) {
    const prev = (i - 1 + n) % n;
    const cosTheta = ux[prev] * ux[i] + uy[prev] * uy[i];
    smooth[i] = Math.max(0, Math.min(1, (cosTheta - 0.35) / 0.30));
    const sx = ux[prev] + ux[i];
    const sy = uy[prev] + uy[i];
    const norm = Math.hypot(sx, sy);
    if (norm > 1e-9) {
      tx[i] = sx / norm;
      ty[i] = sy / norm;
    } else {
      tx[i] = ux[i];
      ty[i] = uy[i];
    }
  }
  const segs = new Float32Array(n * 6);
  for (let i = 0; i < n; i += 1) {
    const prev = (i - 1 + n) % n;
    const j = (i + 1) % n;
    const d = lens[i];
    const h1 = Math.min(d / 3.0, 0.5 * lens[prev]) * smooth[i];
    const h2 = Math.min(d / 3.0, 0.5 * lens[j]) * smooth[j];
    const off = i * 6;
    segs[off] = ringMm[i * 2] + tx[i] * h1;
    segs[off + 1] = ringMm[i * 2 + 1] + ty[i] * h1;
    segs[off + 2] = ringMm[j * 2] - tx[j] * h2;
    segs[off + 3] = ringMm[j * 2 + 1] - ty[j] * h2;
    segs[off + 4] = ringMm[j * 2];
    segs[off + 5] = ringMm[j * 2 + 1];
  }
  return segs;
}

function buildBezierPath2DFromRings(
  ringsMm: readonly Float32Array[],
): Path2D | null {
  if (typeof Path2D === "undefined" || ringsMm.length === 0) return null;
  const path = new Path2D();
  for (let r = 0; r < ringsMm.length; r += 1) {
    const ring = ringsMm[r];
    if (ring.length < 6) continue;
    const segs = ringToCubicBezierSegments(ring);
    if (segs.length === 0) continue;
    path.moveTo(ring[0], ring[1]);
    for (let s = 0; s < segs.length; s += 6) {
      path.bezierCurveTo(
        segs[s],
        segs[s + 1],
        segs[s + 2],
        segs[s + 3],
        segs[s + 4],
        segs[s + 5],
      );
    }
    path.closePath();
  }
  return path;
}

function traceBezierRingsOnContext(
  ctx: CanvasRenderingContext2D,
  ringsMm: readonly Float32Array[],
): void {
  ctx.beginPath();
  for (let r = 0; r < ringsMm.length; r += 1) {
    const ring = ringsMm[r];
    if (ring.length < 6) continue;
    const segs = ringToCubicBezierSegments(ring);
    if (segs.length === 0) continue;
    ctx.moveTo(ring[0], ring[1]);
    if (typeof ctx.bezierCurveTo === "function") {
      for (let s = 0; s < segs.length; s += 6) {
        ctx.bezierCurveTo(
          segs[s],
          segs[s + 1],
          segs[s + 2],
          segs[s + 3],
          segs[s + 4],
          segs[s + 5],
        );
      }
    } else {
      for (let s = 0; s < segs.length; s += 6) {
        ctx.lineTo(segs[s + 4], segs[s + 5]);
      }
    }
    ctx.closePath();
  }
}
function extractSmoothVectorRings(
  field: Float32Array,
  bw: number,
  bh: number,
  offsetXPx: number,
  offsetYPx: number,
  mmPerPx: number,
  taubinIters = 3,
  simplifyEpsMm?: number,
): Float32Array[] {
  const rawRings = marchingSquaresClosedRings(
    field,
    bw,
    bh,
    0.0,
    offsetXPx,
    offsetYPx,
    mmPerPx,
  );
  const eps = simplifyEpsMm ?? 0.12 * mmPerPx;
  const out: Float32Array[] = [];
  for (let r = 0; r < rawRings.length; r += 1) {
    const ring = rawRings[r];
    if ((ring.length >> 1) < 4) continue;
    const sm = taubinIters > 0 ? taubinSmoothClosed(ring, taubinIters) : ring;
    const simp = simplifyClosedRing(sm, eps);
    if ((simp.length >> 1) >= 3) {
      out.push(simp);
    }
  }
  return out;
}
function padScalarFieldNeg1(
  field: Float32Array,
  bw: number,
  bh: number,
): Float32Array {
  const pw = bw + 2;
  const ph = bh + 2;
  const out = new Float32Array(pw * ph).fill(-1.0);
  for (let y = 0; y < bh; y += 1) {
    const sOff = y * bw;
    const dOff = (y + 1) * pw + 1;
    for (let x = 0; x < bw; x += 1) {
      out[dOff + x] = field[sOff + x];
    }
  }
  return out;
}

function buildPrintSimulationLayers(
  cleanLabels: Int32Array,
  palette: ReadonlyArray<readonly [number, number, number]>,
  w: number,
  h: number,
  mmPerPx: number,
  est: PrintResolutionEstimate,
  srcPixelMm = 0,
): {
  footprintRingsMm: Float32Array[];
  footprintPath2d: Path2D | null;
  layers: PrintSimulationLayer[];
} {
  const n = w * h;
  const simplifyEpsMm = 0.75 * Math.max(srcPixelMm, mmPerPx);
  const taubinIters = 5;
  const baseMm = !est.arachne_enabled
    ? est.first_layer_line_width_mm
    : Math.max(est.effective_min_feature_mm, 0.5 * est.nozzle_size_mm);
  const tightMm = !est.arachne_enabled
    ? est.first_layer_line_width_mm
    : est.effective_min_feature_mm;
  const sigmaRoundMm =
    (!est.arachne_enabled
      ? 0.45
      : est.nozzle_size_mm >= 0.3
        ? 0.72
        : 0.46) * baseMm;
  const sigmaTightMm = 0.24 * tightMm;
  const sigmaRoundPx = Math.max(1.0, sigmaRoundMm / Math.max(mmPerPx, 1e-6));
  const sigmaTightPx = Math.max(
    0.25,
    Math.min(0.4, sigmaTightMm / Math.max(mmPerPx, 1e-6)),
  );
  const blurPad = Math.ceil(3.0 * sigmaRoundPx) + 5;
  const broadThreshMm = 0.58 * baseMm;
  const broadHalfK = Math.max(4, Math.round(3.2 * sigmaRoundPx));

  const colorStats: Array<{
    cid: number;
    cnt: number;
    lum: number;
    minX: number;
    maxX: number;
    minY: number;
    maxY: number;
  }> = [];
  for (let cid = 0; cid < palette.length; cid += 1) {
    let cnt = 0;
    let minX = w;
    let maxX = -1;
    let minY = h;
    let maxY = -1;
    for (let y = 0; y < h; y += 1) {
      const row = y * w;
      for (let x = 0; x < w; x += 1) {
        if (cleanLabels[row + x] === cid) {
          cnt += 1;
          if (x < minX) minX = x;
          if (x > maxX) maxX = x;
          if (y < minY) minY = y;
          if (y > maxY) maxY = y;
        }
      }
    }
    if (cnt === 0) continue;
    const [r, g, b] = palette[cid];
    const lum = 0.299 * r + 0.587 * g + 0.114 * b;
    colorStats.push({ cid, cnt, lum, minX, maxX, minY, maxY });
  }
  colorStats.sort((a, b) => b.cnt - a.cnt || b.lum - a.lum || a.cid - b.cid);
  if (colorStats.length === 0) {
    return { footprintRingsMm: [], footprintPath2d: null, layers: [] };
  }

  let isFullyOpaque = true;
  for (let i = 0; i < n; i += 1) {
    if (cleanLabels[i] < 0) {
      isFullyOpaque = false;
      break;
    }
  }

  let sdfOpSmooth: Float32Array | null = null;
  let footprintRingsMm: Float32Array[] = [];
  if (isFullyOpaque) {
    footprintRingsMm = [
      new Float32Array([
        0,
        0,
        est.target_width_mm,
        0,
        est.target_width_mm,
        est.target_height_mm,
        0,
        est.target_height_mm,
      ]),
    ];
  } else {
    const padOp = 2;
    const opW = w + padOp * 2;
    const opH = h + padOp * 2;
    const opN = opW * opH;
    const opMask = new Uint8Array(opN);
    const invOpMask = new Uint8Array(opN).fill(1);
    for (let y = 0; y < h; y += 1) {
      const sRow = y * w;
      const dRow = (y + padOp) * opW + padOp;
      for (let x = 0; x < w; x += 1) {
        if (cleanLabels[sRow + x] >= 0) {
          opMask[dRow + x] = 1;
          invOpMask[dRow + x] = 0;
        }
      }
    }
    const edtOpIn = edtDistanceToZero(opMask, opW, opH, false).dist;
    const edtOpOut = edtDistanceToZero(invOpMask, opW, opH, false).dist;
    const rawOpPad = new Float32Array(opN);
    for (let i = 0; i < opN; i += 1) {
      rawOpPad[i] =
        (opMask[i] ? edtOpIn[i] - 0.5 : -(edtOpOut[i] - 0.5)) * mmPerPx;
    }
    const opPadSmooth = gaussianBlurScalar(rawOpPad, opW, opH, sigmaRoundPx);
    sdfOpSmooth = new Float32Array(n);
    for (let y = 0; y < h; y += 1) {
      const sRow = (y + padOp) * opW + padOp;
      const dRow = y * w;
      for (let x = 0; x < w; x += 1) {
        sdfOpSmooth[dRow + x] = opPadSmooth[sRow + x];
      }
    }
    const fpField = padScalarFieldNeg1(sdfOpSmooth, w, h);
    footprintRingsMm = extractSmoothVectorRings(
      fpField,
      w + 2,
      h + 2,
      -1,
      -1,
      mmPerPx,
      taubinIters,
      simplifyEpsMm,
    );
  }
  const footprintPath2d = buildBezierPath2DFromRings(footprintRingsMm);

  const perColorSdf: Array<{
    cid: number;
    x0: number;
    y0: number;
    x1: number;
    y1: number;
    bw: number;
    bh: number;
    sdfSmooth: Float32Array;
  }> = [];
  const thinFeatureMask = new Uint8Array(n);

  for (let cIdx = 0; cIdx < colorStats.length; cIdx += 1) {
    const st = colorStats[cIdx];
    const x0 = Math.max(0, st.minX - blurPad);
    const x1 = Math.min(w, st.maxX + blurPad + 1);
    const y0 = Math.max(0, st.minY - blurPad);
    const y1 = Math.min(h, st.maxY + blurPad + 1);
    const bw = x1 - x0;
    const bh = y1 - y0;
    const bn = bw * bh;

    const maskPad = new Uint8Array(bn);
    const invMaskPad = new Uint8Array(bn).fill(1);
    for (let sy = 0; sy < bh; sy += 1) {
      const sRow = (y0 + sy) * w + x0;
      const dRow = sy * bw;
      for (let sx = 0; sx < bw; sx += 1) {
        if (cleanLabels[sRow + sx] === st.cid) {
          maskPad[dRow + sx] = 1;
          invMaskPad[dRow + sx] = 0;
        }
      }
    }

    const edtIn = edtDistanceToZero(maskPad, bw, bh, false).dist;
    const edtOut = edtDistanceToZero(invMaskPad, bw, bh, false).dist;
    const rawSdf = new Float32Array(bn);
    for (let i = 0; i < bn; i += 1) {
      rawSdf[i] =
        (maskPad[i] ? edtIn[i] - 0.5 : -(edtOut[i] - 0.5)) * mmPerPx;
    }
    const sdfRound = gaussianBlurScalar(rawSdf, bw, bh, sigmaRoundPx);
    const sdfTight = gaussianBlurScalar(rawSdf, bw, bh, sigmaTightPx);

    const rowBroad = new Uint8Array(bn);
    for (let sy = 0; sy < bh; sy += 1) {
      const rOff = sy * bw;
      let dist = broadHalfK + 1;
      for (let sx = 0; sx < bw; sx += 1) {
        if (rawSdf[rOff + sx] >= broadThreshMm) {
          dist = 0;
          rowBroad[rOff + sx] = 1;
        } else {
          dist += 1;
          if (dist <= broadHalfK) rowBroad[rOff + sx] = 1;
        }
      }
      dist = broadHalfK + 1;
      for (let sx = bw - 1; sx >= 0; sx -= 1) {
        if (rawSdf[rOff + sx] >= broadThreshMm) {
          dist = 0;
          rowBroad[rOff + sx] = 1;
        } else {
          dist += 1;
          if (dist <= broadHalfK) rowBroad[rOff + sx] = 1;
        }
      }
    }
    const sdfSmooth = new Float32Array(bn);
    const colBroad = new Uint8Array(bn);
    for (let sx = 0; sx < bw; sx += 1) {
      let dist = broadHalfK + 1;
      for (let sy = 0; sy < bh; sy += 1) {
        const li = sy * bw + sx;
        if (rowBroad[li]) {
          dist = 0;
          colBroad[li] = 1;
        } else {
          dist += 1;
          if (dist <= broadHalfK) colBroad[li] = 1;
        }
      }
      dist = broadHalfK + 1;
      for (let sy = bh - 1; sy >= 0; sy -= 1) {
        const li = sy * bw + sx;
        if (rowBroad[li]) {
          dist = 0;
          colBroad[li] = 1;
        } else {
          dist += 1;
          if (dist <= broadHalfK) colBroad[li] = 1;
        }
      }
    }
    for (let sy = 0; sy < bh; sy += 1) {
      const gRow = (y0 + sy) * w + x0;
      const rOff = sy * bw;
      for (let sx = 0; sx < bw; sx += 1) {
        const li = rOff + sx;
        const hit = colBroad[li];
        sdfSmooth[li] = hit ? sdfRound[li] : sdfTight[li];
        if (!hit && cleanLabels[gRow + sx] === st.cid) {
          thinFeatureMask[gRow + sx] = 1;
        }
      }
    }

    perColorSdf.push({ cid: st.cid, x0, y0, x1, y1, bw, bh, sdfSmooth });
  }

  const tuckMm = 0.55 * mmPerPx;
  const layers: PrintSimulationLayer[] = [];

  for (let orderIdx = 0; orderIdx < perColorSdf.length; orderIdx += 1) {
    const cur = perColorSdf[orderIdx];
    const rgb = palette[cur.cid];
    const colorHex = rgbToHexStr(rgb[0], rgb[1], rgb[2]);

    if (orderIdx === 0) {
      layers.push({
        colorHex,
        rgb,
        ringsMm: footprintRingsMm,
        path2d: footprintPath2d,
        isBaseFill: true,
      });
      continue;
    }

    const bn = cur.bw * cur.bh;
    const rival = new Float32Array(bn).fill(-1e6);
    for (let otherIdx = 0; otherIdx < perColorSdf.length; otherIdx += 1) {
      if (otherIdx === orderIdx) continue;
      const oth = perColorSdf[otherIdx];
      const ix0 = Math.max(cur.x0, oth.x0);
      const iy0 = Math.max(cur.y0, oth.y0);
      const ix1 = Math.min(cur.x1, oth.x1);
      const iy1 = Math.min(cur.y1, oth.y1);
      if (ix0 >= ix1 || iy0 >= iy1) continue;

      const isBehind = otherIdx < orderIdx;
      for (let gy = iy0; gy < iy1; gy += 1) {
        const curRow = (gy - cur.y0) * cur.bw;
        const othRow = (gy - oth.y0) * oth.bw;
        const gRow = gy * w;
        for (let gx = ix0; gx < ix1; gx += 1) {
          const ci = curRow + (gx - cur.x0);
          let oVal = oth.sdfSmooth[othRow + (gx - oth.x0)];
          if (
            thinFeatureMask[gRow + gx] &&
            cleanLabels[gRow + gx] === cur.cid &&
            oVal > 0
          ) {
            oVal = 0;
          }
          const cand = isBehind ? oVal : oVal - tuckMm;
          if (cand > rival[ci]) {
            rival[ci] = cand;
          }
        }
      }
    }

    const field = new Float32Array(bn);
    for (let sy = 0; sy < cur.bh; sy += 1) {
      const lRow = sy * cur.bw;
      const gRow = (cur.y0 + sy) * w + cur.x0;
      for (let sx = 0; sx < cur.bw; sx += 1) {
        const li = lRow + sx;
        let fVal = cur.sdfSmooth[li] - rival[li];
        if (sdfOpSmooth !== null) {
          const opLimit = sdfOpSmooth[gRow + sx] + tuckMm;
          if (opLimit < fVal) fVal = opLimit;
        }
        field[li] = fVal;
      }
    }

    const fieldPad = padScalarFieldNeg1(field, cur.bw, cur.bh);
    const ringsMm = extractSmoothVectorRings(
      fieldPad,
      cur.bw + 2,
      cur.bh + 2,
      cur.x0 - 1,
      cur.y0 - 1,
      mmPerPx,
      taubinIters,
      simplifyEpsMm,
    );
    if (ringsMm.length > 0) {
      layers.push({
        colorHex,
        rgb,
        ringsMm,
        path2d: buildBezierPath2DFromRings(ringsMm),
        isBaseFill: false,
      });
    }
  }

  return { footprintRingsMm, footprintPath2d, layers };
}

function emptyPlan(est: PrintResolutionEstimate): PrintSimulationPlan {
  return {
    widthMm: est.target_width_mm,
    heightMm: est.target_height_mm,
    estimate: est,
    footprintRingsMm: [],
    footprintPath2d: null,
    layers: [],
  };
}

export function buildPrintSimulationPlan(
  srcRgba: Uint8ClampedArray | Uint8Array,
  srcW: number,
  srcH: number,
  options: PrintSimulationOptions = {},
): PrintSimulationPlan {
  if (srcW <= 0 || srcH <= 0 || srcRgba.length < srcW * srcH * 4) {
    throw new Error("srcRgba must contain width * height * 4 RGBA bytes");
  }

  const inferredHeightMm =
    options.targetHeightMm !== null &&
    options.targetHeightMm !== undefined &&
    Number(options.targetHeightMm) > 0
      ? Number(options.targetHeightMm)
      : (Number(options.targetWidthMm) > 0
          ? Number(options.targetWidthMm)
          : 60.0) *
        (srcH / srcW);

  const est = estimatePrintResolution({
    ...options,
    targetHeightMm: inferredHeightMm,
  });

  if (srcW <= 1 || srcH <= 1) {
    return emptyPlan(est);
  }

  const targetPpm =
    est.nozzle_size_mm <= 0.26
      ? SIM_TARGET_PX_PER_MM_02
      : SIM_TARGET_PX_PER_MM_04;
  const desiredW = Math.round(est.target_width_mm * targetPpm);
  let workW = Math.max(
    SIM_MIN_WORK_EDGE_PX,
    Math.min(SIM_MAX_WORK_EDGE_PX, desiredW),
  );
  let workH = Math.max(2, Math.round(workW * (srcH / srcW)));
  if (Math.max(workW, workH) > SIM_MAX_WORK_EDGE_PX) {
    const scaleDown = SIM_MAX_WORK_EDGE_PX / Math.max(workW, workH);
    workW = Math.max(2, Math.round(workW * scaleDown));
    workH = Math.max(2, Math.round(workH * scaleDown));
  }

  const mmPerPx = est.target_width_mm / workW;
  const srcIsDiscrete = isSourceDiscreteColorImage(srcRgba, srcW, srcH);
  const useNearest =
    est.modeling_mode === "pixel" || srcW < workW || srcIsDiscrete;
  const resampled = resampleRgbaToWork(
    srcRgba,
    srcW,
    srcH,
    workW,
    workH,
    useNearest,
  );
  const workRgb =
    !useNearest && srcW > Math.floor(workW * 1.25)
      ? preserveThinDarkLineart(
          srcRgba,
          srcW,
          srcH,
          resampled.rgb,
          workW,
          workH,
        )
      : resampled.rgb;

  const explicitPal = parsePaletteHexes(options.paletteHexes);
  const { labels: rawLabels, palette } = segmentCleanColorLabels(
    workRgb,
    resampled.alpha,
    workW,
    workH,
    explicitPal,
  );
  if (palette.length === 0) {
    return emptyPlan(est);
  }

  const cleanLabels = absorbUnprintableMicroComponents(
    rawLabels,
    palette.length,
    workW,
    workH,
    mmPerPx,
    est,
  );
  const smooth = buildPrintSimulationLayers(
    cleanLabels,
    palette,
    workW,
    workH,
    mmPerPx,
    est,
    est.target_width_mm / Math.max(1, srcW),
  );

  return {
    widthMm: est.target_width_mm,
    heightMm: est.target_height_mm,
    estimate: est,
    footprintRingsMm: smooth.footprintRingsMm,
    footprintPath2d: smooth.footprintPath2d,
    layers: smooth.layers,
  };
}

export function renderPrintSimulationToContext(
  ctx: CanvasRenderingContext2D,
  plan: PrintSimulationPlan,
  rect: RenderPrintSimulationOptions,
): void {
  const { destX, destY, destWidth, destHeight } = rect;
  if (
    destWidth <= 0 ||
    destHeight <= 0 ||
    plan.widthMm <= 0 ||
    plan.heightMm <= 0 ||
    plan.layers.length === 0
  ) {
    return;
  }

  const sx = destWidth / plan.widthMm;
  const sy = destHeight / plan.heightMm;
  ctx.save();
  ctx.translate(destX, destY);
  ctx.scale(sx, sy);
  if (plan.footprintPath2d && typeof ctx.clip === "function") {
    ctx.clip(plan.footprintPath2d, "evenodd");
  } else if (plan.footprintRingsMm.length > 0 && typeof ctx.clip === "function") {
    traceBezierRingsOnContext(ctx, plan.footprintRingsMm);
    ctx.clip("evenodd");
  }
  for (let i = 0; i < plan.layers.length; i += 1) {
    const layer = plan.layers[i];
    ctx.fillStyle = layer.colorHex;
    if (layer.path2d) {
      ctx.fill(layer.path2d, "evenodd");
    } else {
      traceBezierRingsOnContext(ctx, layer.ringsMm);
      if (typeof ctx.fill === "function") {
        ctx.fill("evenodd");
      }
    }
  }
  ctx.restore();
}
