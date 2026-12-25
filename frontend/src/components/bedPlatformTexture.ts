import * as THREE from "three";

const BED_TEXTURE_PIXELS_PER_MM = 2;
const BED_TEXTURE_RASTER_SCALE = 4;
const BED_TEXTURE_MAX_RASTER_EDGE_PX = 4096;
const BED_GRID_INSET_MM = 5;
const BED_FINE_GRID_STEP_MM = 10;
const BED_FINE_GRID_DASH_PX = 2;
const BED_FINE_GRID_GAP_PX = 8;
const BED_CORNER_BRANDING_INSET_MM = 12;
const BED_CORNER_BRANDING_BOTTOM_INSET_MM = 24;

export const BED_SURFACE_MARGIN_PX = 4;
export const BED_OUTER_RADIUS_MM = 8;
export const LUMINA_BED_MARK_URL = "./lumina-mark.png";

/**
 * Exact non-transparent glyph bounds of the untouched official 512x512 Lumina mark
 * (electron/assets/icon.png -> frontend/public/lumina-mark.png).
 */
export const LUMINA_MARK_CONTENT_BOX = {
  sourceWidth: 512,
  sourceHeight: 512,
  x: 99,
  y: 41,
  width: 310,
  height: 424,
} as const;

const LUMINA_MARK_ASPECT_RATIO =
  LUMINA_MARK_CONTENT_BOX.width / LUMINA_MARK_CONTENT_BOX.height;
const BED_SURFACE_BORDER_WIDTH_PX = 2;

export interface BedUvBounds {
  minU: number;
  minV: number;
  maxU: number;
  maxV: number;
}

export interface BedTextureLayout {
  pixelsPerMm: number;
  gridInsetMm: number;
  fineGridDashPx: readonly number[];
  fineGridDashOffsetPx: {
    horizontal: number;
    vertical: number;
  };
  surface: {
    insetPx: number;
    outerRadiusPx: number;
    innerRadiusPx: number;
    borderWidthPx: number;
  };
  branding: {
    wordmark: string;
    dimensionLabel: string;
    baselinePx: number;
    dimensionBaselinePx: number;
    slicerLogoXpx: number;
    slicerLogoYpx: number;
    slicerLogoSizePx: number;
    watermarkXpx: number;
    watermarkYpx: number;
    watermarkWidthPx: number;
    watermarkHeightPx: number;
    footerMarkXpx: number;
    footerMarkYpx: number;
    footerMarkWidthPx: number;
    footerMarkHeightPx: number;
    wordmarkXpx: number;
    wordmarkCenterPx: number;
    centerLogoUvBounds: BedUvBounds;
    dimensionRightPx: number;
    fontSizePx: number;
  };
  gridBoundsPx: {
    left: number;
    top: number;
    right: number;
    bottom: number;
  };
}

export interface BedTextureRasterSize {
  rasterWidthPx: number;
  rasterHeightPx: number;
  rasterScale: number;
}

export interface BedTextureColors {
  bedBase: string;
  bedInner: string;
  bedFineGrid: string;
  bedBoldGrid: string;
  bedBorder: string;
  bedBrand: string;
}

export interface BedTextureSvgOptions {
  widthMm: number;
  heightMm: number;
  colors: BedTextureColors;
  gridVisible: boolean;
  isDark?: boolean;
  luminaMarkDataUrl: string | null;
  luminaMarkImage?: HTMLImageElement | null;
  slicerLogoDataUrl: string | null;
  slicerLogoAspectRatio: number;
  omitCanvasBranding?: boolean;
}

export interface BedTextureLoadRequest {
  ready: Promise<THREE.Texture | null>;
  cancel: () => void;
}

function getSilkscreenOpacities(isDark: boolean): {
  markOpacity: number;
  footerMarkOpacity: number;
  footerTextOpacity: number;
  slicerOpacity: number;
} {
  return isDark
    ? {
        markOpacity: 0.7,
        footerMarkOpacity: 0.72,
        footerTextOpacity: 0.72,
        slicerOpacity: 0.55,
      }
    : {
        markOpacity: 0.62,
        footerMarkOpacity: 0.65,
        footerTextOpacity: 0.72,
        slicerOpacity: 0.55,
      };
}

function isDarkHexColor(hex: string): boolean {
  if (!/^#[0-9a-f]{6}$/i.test(hex)) return false;
  const r = Number.parseInt(hex.slice(1, 3), 16);
  const g = Number.parseInt(hex.slice(3, 5), 16);
  const b = Number.parseInt(hex.slice(5, 7), 16);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b < 128;
}

function waitForDocumentFonts(): Promise<void> {
  if (typeof document === "undefined" || !("fonts" in document) || !document.fonts?.ready) {
    return Promise.resolve();
  }
  return Promise.race([
    document.fonts.ready.then(() => undefined).catch(() => undefined),
    new Promise<void>((resolve) => setTimeout(resolve, 600)),
  ]);
}

function tryCreateRasterCanvas(
  width: number,
  height: number,
): { canvas: HTMLCanvasElement; context: CanvasRenderingContext2D } | null {
  if (typeof document === "undefined") return null;
  try {
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext("2d");
    if (!context) return null;
    return { canvas, context };
  } catch {
    return null;
  }
}

function drawCanvasBranding(
  context: CanvasRenderingContext2D,
  options: BedTextureSvgOptions,
  layout: BedTextureLayout,
  raster: BedTextureRasterSize,
): void {
  const { branding } = layout;
  const scale = raster.rasterScale;
  const isDark = options.isDark ?? isDarkHexColor(options.colors.bedInner);
  const opacities = getSilkscreenOpacities(isDark);

  context.save();
  context.imageSmoothingEnabled = true;
  context.imageSmoothingQuality = "high";

  // 1. Centered authentic official L mark only, composited transparently right over the intact grid.
  if (options.luminaMarkImage) {
    const img = options.luminaMarkImage;
    const nw = img.naturalWidth || img.width;
    const nh = img.naturalHeight || img.height;
    const useOfficialCrop =
      nw === LUMINA_MARK_CONTENT_BOX.sourceWidth &&
      nh === LUMINA_MARK_CONTENT_BOX.sourceHeight;
    const sx = useOfficialCrop ? LUMINA_MARK_CONTENT_BOX.x : 0;
    const sy = useOfficialCrop ? LUMINA_MARK_CONTENT_BOX.y : 0;
    const sw = useOfficialCrop ? LUMINA_MARK_CONTENT_BOX.width : nw;
    const sh = useOfficialCrop ? LUMINA_MARK_CONTENT_BOX.height : nh;

    if (sw > 0 && sh > 0) {
      // Center silkscreen L mark
      context.save();
      context.globalAlpha = opacities.markOpacity;
      context.drawImage(
        img,
        sx,
        sy,
        sw,
        sh,
        branding.watermarkXpx * scale,
        branding.watermarkYpx * scale,
        branding.watermarkWidthPx * scale,
        branding.watermarkHeightPx * scale,
      );
      context.restore();

      // Bottom-left footer small official L mark (balanced with right-side slicer logo height)
      context.save();
      context.globalAlpha = opacities.footerMarkOpacity;
      context.drawImage(
        img,
        sx,
        sy,
        sw,
        sh,
        branding.footerMarkXpx * scale,
        branding.footerMarkYpx * scale,
        branding.footerMarkWidthPx * scale,
        branding.footerMarkHeightPx * scale,
      );
      context.restore();
    }
  }

  // 2. Original footer bar: bottom-left "Lumina Studio" (MiSans Semibold) + bottom-right dimensions (MiSans Medium).
  context.save();
  const footerFontPx = branding.fontSizePx * scale;
  context.globalAlpha = opacities.footerTextOpacity;
  context.fillStyle = options.colors.bedBrand;
  context.textBaseline = "alphabetic";

  context.font = `600 ${footerFontPx}px "MiSans", sans-serif`;
  if ("letterSpacing" in context) {
    (context as CanvasRenderingContext2D & { letterSpacing: string }).letterSpacing =
      `${(-0.01 * footerFontPx).toFixed(2)}px`;
  }
  context.textAlign = "left";
  context.fillText(
    branding.wordmark,
    branding.wordmarkXpx * scale,
    branding.baselinePx * scale,
  );

  context.font = `500 ${footerFontPx}px "MiSans", sans-serif`;
  if ("letterSpacing" in context) {
    (context as CanvasRenderingContext2D & { letterSpacing: string }).letterSpacing = "0px";
  }
  context.textAlign = "right";
  context.fillText(
    branding.dimensionLabel,
    branding.dimensionRightPx * scale,
    branding.dimensionBaselinePx * scale,
  );
  context.restore();

  context.restore();
}

/** Load one SVG+Canvas bed texture without exposing it before fonts and artwork are ready. */
export function createBedTextureRequest(
  options: BedTextureSvgOptions,
): BedTextureLoadRequest {
  const layout = computeBedTextureLayout(options.widthMm, options.heightMm);
  const raster = computeBedTextureRasterSize(options.widthMm, options.heightMm);
  const rasterCanvas = tryCreateRasterCanvas(
    raster.rasterWidthPx,
    raster.rasterHeightPx,
  );

  const image = new Image();
  let texture: THREE.Texture | null = null;
  let settled = false;
  let cancelled = false;
  let resolveReady!: (value: THREE.Texture | null) => void;
  const ready = new Promise<THREE.Texture | null>((resolve) => {
    resolveReady = resolve;
  });

  const cleanup = () => {
    image.removeEventListener("load", handleLoad);
    image.removeEventListener("error", handleError);
  };
  const finish = (value: THREE.Texture | null) => {
    if (settled) return;
    settled = true;
    cleanup();
    resolveReady(value);
  };

  const configureTexture = (next: THREE.Texture): THREE.Texture => {
    next.colorSpace = THREE.SRGBColorSpace;
    next.magFilter = THREE.LinearFilter;
    next.minFilter = THREE.LinearMipmapLinearFilter;
    next.generateMipmaps = true;
    next.anisotropy = 4;
    next.needsUpdate = true;
    return next;
  };

  const handleLoad = () => {
    if (cancelled) return;
    if (rasterCanvas) {
      void waitForDocumentFonts().then(() => {
        if (cancelled || settled) return;
        const { canvas, context } = rasterCanvas;
        context.clearRect(0, 0, canvas.width, canvas.height);
        context.drawImage(image, 0, 0, canvas.width, canvas.height);
        drawCanvasBranding(context, options, layout, raster);
        texture = configureTexture(new THREE.CanvasTexture(canvas));
        finish(texture);
      });
      return;
    }

    texture = configureTexture(new THREE.Texture(image));
    finish(texture);
  };

  const handleError = () => {
    texture?.dispose();
    texture = null;
    finish(null);
  };

  image.addEventListener("load", handleLoad, { once: true });
  image.addEventListener("error", handleError, { once: true });
  const svg = buildBedTextureSvg({
    ...options,
    omitCanvasBranding: Boolean(rasterCanvas),
  });
  image.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;

  return {
    ready,
    cancel: () => {
      cancelled = true;
      if (settled) return;
      texture?.dispose();
      texture = null;
      finish(null);
    },
  };
}

/** Keep the current material map until its complete replacement can be shown. */
export function stageBedTextureReplacement(
  material: THREE.MeshStandardMaterial,
  request: BedTextureLoadRequest,
  fallbackColor: string,
): () => void {
  let active = true;
  let committed = false;
  if (material.map === null) {
    material.color.set(fallbackColor);
  }

  void request.ready.then((nextTexture) => {
    if (nextTexture === null) return;
    if (!active) {
      nextTexture.dispose();
      return;
    }

    committed = true;
    const previousTexture = material.map;
    material.map = nextTexture;
    material.color.set(0xffffff);
    material.needsUpdate = true;
    if (previousTexture && previousTexture !== nextTexture) {
      previousTexture.dispose();
    }
  });

  return () => {
    active = false;
    if (!committed) {
      request.cancel();
    }
  };
}

/**
 * Resolve the SVG raster target while keeping all artwork in logical bed pixels.
 * 计算 SVG 纹理栅格尺寸，同时保持热床图案的逻辑尺寸不变。
 */
export function computeBedTextureRasterSize(
  widthMm: number,
  heightMm: number,
): BedTextureRasterSize {
  const logicalWidthPx = widthMm * BED_TEXTURE_PIXELS_PER_MM;
  const logicalHeightPx = heightMm * BED_TEXTURE_PIXELS_PER_MM;
  const desiredLongestEdgePx =
    Math.max(logicalWidthPx, logicalHeightPx) * BED_TEXTURE_RASTER_SCALE;
  const capFactor = Math.min(
    1,
    BED_TEXTURE_MAX_RASTER_EDGE_PX / desiredLongestEdgePx,
  );
  const rasterScale = BED_TEXTURE_RASTER_SCALE * capFactor;

  return {
    rasterWidthPx: Math.max(
      1,
      Math.round(logicalWidthPx * rasterScale),
    ),
    rasterHeightPx: Math.max(
      1,
      Math.round(logicalHeightPx * rasterScale),
    ),
    rasterScale,
  };
}

/**
 * Resolve the texture-space bounds for a near-edge printable grid, centered L mark, and bottom footer bar.
 * 计算贴近热床边缘的可打印网格、居中官方 L 图形标识及底部信息横条布局。
 */
export function computeBedTextureLayout(
  widthMm: number,
  heightMm: number,
): BedTextureLayout {
  const insetPx = BED_GRID_INSET_MM * BED_TEXTURE_PIXELS_PER_MM;
  const textureWidthPx = widthMm * BED_TEXTURE_PIXELS_PER_MM;
  const textureHeightPx = heightMm * BED_TEXTURE_PIXELS_PER_MM;
  const outerRadiusPx = Math.min(
    BED_OUTER_RADIUS_MM * BED_TEXTURE_PIXELS_PER_MM,
    textureWidthPx / 2,
    textureHeightPx / 2,
  );
  const shorterTextureEdgePx = Math.min(textureWidthPx, textureHeightPx);
  const cornerBrandingInsetPx =
    BED_CORNER_BRANDING_INSET_MM * BED_TEXTURE_PIXELS_PER_MM;
  const cornerBrandingBottomInsetPx =
    BED_CORNER_BRANDING_BOTTOM_INSET_MM * BED_TEXTURE_PIXELS_PER_MM;

  // Original bottom footer row: bottom-left [small L + "Lumina"] + bottom-right [dimensions + slicer logo]
  const fontSizePx = Math.max(
    10,
    Math.round(shorterTextureEdgePx * 0.019),
  );
  const slicerLogoSizePx = Math.min(
    22,
    Math.max(12, Math.round(shorterTextureEdgePx * 0.042)),
  );
  const footerMarkHeightPx = slicerLogoSizePx;
  const footerMarkWidthPx = Math.round(
    footerMarkHeightPx * LUMINA_MARK_ASPECT_RATIO,
  );
  const footerMarkXpx = cornerBrandingInsetPx;
  const footerMarkYpx =
    textureHeightPx - cornerBrandingBottomInsetPx - footerMarkHeightPx;
  const brandingBaselinePx =
    textureHeightPx -
    cornerBrandingBottomInsetPx -
    slicerLogoSizePx / 2 +
    fontSizePx * 0.35;
  const wordmarkXpx = footerMarkXpx + footerMarkWidthPx + 7;
  const wordmarkCenterPx = wordmarkXpx + fontSizePx * 3.4;

  // Solo centered official L mark: poised ~14.5% of shorter edge, completely covered by standard models
  const watermarkHeightPx = Math.min(
    112,
    Math.max(48, Math.round(shorterTextureEdgePx * 0.145)),
  );
  const watermarkWidthPx = Math.round(
    watermarkHeightPx * LUMINA_MARK_ASPECT_RATIO,
  );
  const watermarkXpx = Math.round(textureWidthPx / 2 - watermarkWidthPx / 2);
  const watermarkYpx = Math.round(textureHeightPx / 2 - watermarkHeightPx / 2);

  // Exact UV bounds of the centered L mark (Texture.flipY = true: v = 1 - y / height)
  const centerLogoUvBounds: BedUvBounds = {
    minU: watermarkXpx / textureWidthPx,
    maxU: (watermarkXpx + watermarkWidthPx) / textureWidthPx,
    minV: 1 - (watermarkYpx + watermarkHeightPx) / textureHeightPx,
    maxV: 1 - watermarkYpx / textureHeightPx,
  };

  const fineGridDashPeriodPx =
    BED_FINE_GRID_DASH_PX + BED_FINE_GRID_GAP_PX;
  const fineGridClearJunctionPhasePx =
    BED_FINE_GRID_DASH_PX + BED_FINE_GRID_GAP_PX / 2;
  const resolveFineGridDashOffsetPx = (
    axisCenterPx: number,
    pathStartPx: number,
  ) => {
    const phasePx =
      (((axisCenterPx - pathStartPx) % fineGridDashPeriodPx) +
        fineGridDashPeriodPx) %
      fineGridDashPeriodPx;
    return (
      (fineGridClearJunctionPhasePx - phasePx + fineGridDashPeriodPx) %
      fineGridDashPeriodPx
    );
  };

  return {
    pixelsPerMm: BED_TEXTURE_PIXELS_PER_MM,
    gridInsetMm: BED_GRID_INSET_MM,
    fineGridDashPx: [BED_FINE_GRID_DASH_PX, BED_FINE_GRID_GAP_PX],
    fineGridDashOffsetPx: {
      horizontal: resolveFineGridDashOffsetPx(
        textureWidthPx / 2,
        insetPx,
      ),
      vertical: resolveFineGridDashOffsetPx(
        textureHeightPx / 2,
        insetPx,
      ),
    },
    surface: {
      insetPx: BED_SURFACE_MARGIN_PX,
      outerRadiusPx,
      innerRadiusPx: Math.max(0, outerRadiusPx - BED_SURFACE_MARGIN_PX),
      borderWidthPx: BED_SURFACE_BORDER_WIDTH_PX,
    },
    branding: {
      wordmark: "Lumina Studio",
      dimensionLabel: `${widthMm} × ${heightMm} mm`,
      baselinePx: brandingBaselinePx,
      dimensionBaselinePx: brandingBaselinePx,
      slicerLogoXpx: textureWidthPx - cornerBrandingInsetPx - slicerLogoSizePx,
      slicerLogoYpx:
        textureHeightPx -
        cornerBrandingBottomInsetPx -
        slicerLogoSizePx,
      slicerLogoSizePx,
      watermarkXpx,
      watermarkYpx,
      watermarkWidthPx,
      watermarkHeightPx,
      footerMarkXpx,
      footerMarkYpx,
      footerMarkWidthPx,
      footerMarkHeightPx,
      wordmarkXpx,
      wordmarkCenterPx,
      centerLogoUvBounds,
      dimensionRightPx:
        textureWidthPx - cornerBrandingInsetPx - slicerLogoSizePx - 12,
      fontSizePx,
    },
    gridBoundsPx: {
      left: insetPx,
      top: insetPx,
      right: textureWidthPx - insetPx,
      bottom: textureHeightPx - insetPx,
    },
  };
}

/**
 * Return grid-line positions mirrored around the physical center of one axis.
 * 返回围绕热床单轴物理中心成对镜像的网格线位置。
 */
export function computeCenteredGridLinePositions(
  lengthMm: number,
  insetMm: number,
  stepMm: number,
  pixelsPerMm: number,
): number[] {
  const lengthPx = lengthMm * pixelsPerMm;
  const insetPx = insetMm * pixelsPerMm;
  const stepPx = stepMm * pixelsPerMm;
  if (
    !Number.isFinite(lengthPx) ||
    !Number.isFinite(insetPx) ||
    !Number.isFinite(stepPx) ||
    lengthPx <= 0 ||
    stepPx <= 0 ||
    insetPx < 0 ||
    insetPx * 2 >= lengthPx
  ) {
    return [];
  }

  const centerPx = lengthPx / 2;
  const minimumPx = insetPx;
  const maximumPx = lengthPx - insetPx;
  const leftLines: number[] = [];
  const rightLines: number[] = [];

  for (let offsetPx = stepPx; ; offsetPx += stepPx) {
    const leftPx = centerPx - offsetPx;
    const rightPx = centerPx + offsetPx;
    if (leftPx < minimumPx && rightPx > maximumPx) break;
    if (leftPx >= minimumPx) leftLines.push(leftPx);
    if (rightPx <= maximumPx) rightLines.push(rightPx);
  }

  return [...leftLines.reverse(), centerPx, ...rightLines];
}

function escapeSvgText(value: string): string {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll('"', "&quot;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function buildSvgGridLines(
  widthMm: number,
  heightMm: number,
  layout: BedTextureLayout,
  colors: BedTextureColors,
): string {
  const { left, top, right, bottom } = layout.gridBoundsPx;
  const fineVerticalLines = computeCenteredGridLinePositions(
    widthMm,
    layout.gridInsetMm,
    BED_FINE_GRID_STEP_MM,
    layout.pixelsPerMm,
  );
  const fineHorizontalLines = computeCenteredGridLinePositions(
    heightMm,
    layout.gridInsetMm,
    BED_FINE_GRID_STEP_MM,
    layout.pixelsPerMm,
  );
  const boldVerticalLines = computeCenteredGridLinePositions(
    widthMm,
    layout.gridInsetMm,
    50,
    layout.pixelsPerMm,
  );
  const boldHorizontalLines = computeCenteredGridLinePositions(
    heightMm,
    layout.gridInsetMm,
    50,
    layout.pixelsPerMm,
  );
  const verticalLine = (x: number) =>
    `<line x1="${x}" y1="${top}" x2="${x}" y2="${bottom}"/>`;
  const horizontalLine = (y: number) =>
    `<line x1="${left}" y1="${y}" x2="${right}" y2="${y}"/>`;

  return [
    `<g fill="none" stroke="${escapeSvgText(colors.bedFineGrid)}" stroke-width="1" stroke-linecap="round" stroke-dasharray="${layout.fineGridDashPx.join(" ")}">`,
    `<g stroke-dashoffset="${layout.fineGridDashOffsetPx.vertical}">`,
    ...fineVerticalLines.map(verticalLine),
    "</g>",
    `<g stroke-dashoffset="${layout.fineGridDashOffsetPx.horizontal}">`,
    ...fineHorizontalLines.map(horizontalLine),
    "</g>",
    "</g>",
    `<g fill="none" stroke="${escapeSvgText(colors.bedBoldGrid)}" stroke-width="2">`,
    ...boldVerticalLines.map(verticalLine),
    ...boldHorizontalLines.map(horizontalLine),
    "</g>",
  ].join("");
}

function buildSvgBranding(
  layout: BedTextureLayout,
  brandColor: string,
  isDark: boolean,
  luminaMarkDataUrl: string | null,
  slicerLogoDataUrl: string | null,
  slicerLogoAspectRatio: number,
  omitCanvasBranding: boolean,
): string {
  const branding = layout.branding;
  const opacities = getSilkscreenOpacities(isDark);
  const elements: string[] = [];

  if (slicerLogoDataUrl) {
    const aspect =
      Number.isFinite(slicerLogoAspectRatio) && slicerLogoAspectRatio > 0
        ? slicerLogoAspectRatio
        : 1;
    const logoWidth =
      aspect >= 1
        ? branding.slicerLogoSizePx
        : branding.slicerLogoSizePx * aspect;
    const logoHeight =
      aspect >= 1
        ? branding.slicerLogoSizePx / aspect
        : branding.slicerLogoSizePx;
    elements.push(
      `<image href="${escapeSvgText(slicerLogoDataUrl)}" x="${branding.slicerLogoXpx}" y="${branding.slicerLogoYpx + (branding.slicerLogoSizePx - logoHeight) / 2}" width="${logoWidth}" height="${logoHeight}" opacity="${opacities.slicerOpacity}"/>`,
    );
  }

  if (omitCanvasBranding) {
    return elements.join("");
  }

  if (luminaMarkDataUrl) {
    // Map the 512x512 official asset so its tight 310x424 glyph fills both the centered mark and footer mark cleanly.
    const pushMappedLuminaMark = (
      x: number,
      y: number,
      width: number,
      height: number,
      opacity: number,
    ) => {
      const scaleX = width / LUMINA_MARK_CONTENT_BOX.width;
      const scaleY = height / LUMINA_MARK_CONTENT_BOX.height;
      const imageWidth = LUMINA_MARK_CONTENT_BOX.sourceWidth * scaleX;
      const imageHeight = LUMINA_MARK_CONTENT_BOX.sourceHeight * scaleY;
      const imageX = x - LUMINA_MARK_CONTENT_BOX.x * scaleX;
      const imageY = y - LUMINA_MARK_CONTENT_BOX.y * scaleY;
      elements.push(
        `<image href="${escapeSvgText(luminaMarkDataUrl)}" x="${imageX.toFixed(2)}" y="${imageY.toFixed(2)}" width="${imageWidth.toFixed(2)}" height="${imageHeight.toFixed(2)}" opacity="${opacity}"/>`,
      );
    };

    pushMappedLuminaMark(
      branding.watermarkXpx,
      branding.watermarkYpx,
      branding.watermarkWidthPx,
      branding.watermarkHeightPx,
      opacities.markOpacity,
    );
    pushMappedLuminaMark(
      branding.footerMarkXpx,
      branding.footerMarkYpx,
      branding.footerMarkWidthPx,
      branding.footerMarkHeightPx,
      opacities.footerMarkOpacity,
    );
  }

  const escapedBrandColor = escapeSvgText(brandColor);
  const wordmarkStyle = `fill="${escapedBrandColor}" opacity="${opacities.footerTextOpacity}" font-family="MiSans,sans-serif" font-size="${branding.fontSizePx}" font-weight="600"`;
  const dimensionStyle = `fill="${escapedBrandColor}" opacity="${opacities.footerTextOpacity}" font-family="MiSans,sans-serif" font-size="${branding.fontSizePx}" font-weight="500"`;
  elements.push(
    `<text x="${branding.wordmarkXpx}" y="${branding.baselinePx}" text-anchor="start" ${wordmarkStyle}>${escapeSvgText(branding.wordmark)}</text>`,
    `<text x="${branding.dimensionRightPx}" y="${branding.dimensionBaselinePx}" text-anchor="end" ${dimensionStyle}>${escapeSvgText(branding.dimensionLabel)}</text>`,
  );

  return elements.join("");
}

/**
 * Build scalable vector artwork for the print-bed surface.
 * 生成可缩放的热床表面矢量图案。
 */
export function buildBedTextureSvg({
  widthMm,
  heightMm,
  colors,
  gridVisible,
  isDark,
  luminaMarkDataUrl,
  slicerLogoDataUrl,
  slicerLogoAspectRatio,
  omitCanvasBranding = false,
}: BedTextureSvgOptions): string {
  const layout = computeBedTextureLayout(widthMm, heightMm);
  const raster = computeBedTextureRasterSize(widthMm, heightMm);
  const logicalWidthPx = widthMm * layout.pixelsPerMm;
  const logicalHeightPx = heightMm * layout.pixelsPerMm;
  const { insetPx, innerRadiusPx, borderWidthPx } = layout.surface;
  const innerWidthPx = logicalWidthPx - insetPx * 2;
  const innerHeightPx = logicalHeightPx - insetPx * 2;
  const resolvedDark = isDark ?? isDarkHexColor(colors.bedInner);
  const grid = gridVisible
    ? buildSvgGridLines(widthMm, heightMm, layout, colors)
    : "";

  // Preserve only the original bottom footer strip clearance; zero center cutout or feathering around the L mark.
  return [
    `<svg xmlns="http://www.w3.org/2000/svg" width="${raster.rasterWidthPx}" height="${raster.rasterHeightPx}" viewBox="0 0 ${logicalWidthPx} ${logicalHeightPx}" shape-rendering="geometricPrecision" text-rendering="geometricPrecision">`,
    `<rect width="${logicalWidthPx}" height="${logicalHeightPx}" fill="${escapeSvgText(colors.bedBase)}"/>`,
    `<rect x="${insetPx}" y="${insetPx}" width="${innerWidthPx}" height="${innerHeightPx}" rx="${innerRadiusPx}" fill="${escapeSvgText(colors.bedInner)}"/>`,
    `<defs><mask id="bed-grid-branding"><rect width="${logicalWidthPx}" height="${logicalHeightPx}" fill="white"/><rect x="${layout.gridBoundsPx.left}" y="${layout.branding.slicerLogoYpx - 8}" width="${layout.gridBoundsPx.right - layout.gridBoundsPx.left}" height="${layout.branding.slicerLogoSizePx + 16}" fill="black"/></mask></defs>`,
    `<g mask="url(#bed-grid-branding)">${grid}</g>`,
    `<rect x="${insetPx}" y="${insetPx}" width="${innerWidthPx}" height="${innerHeightPx}" rx="${innerRadiusPx}" fill="none" stroke="${escapeSvgText(colors.bedBorder)}" stroke-width="${borderWidthPx}"/>`,
    buildSvgBranding(
      layout,
      colors.bedBrand,
      resolvedDark,
      luminaMarkDataUrl,
      slicerLogoDataUrl,
      slicerLogoAspectRatio,
      omitCanvasBranding,
    ),
    "</svg>",
  ].join("");
}

/**
 * Map a centered bed-space Y coordinate to an upright texture V coordinate.
 * 将以热床中心为原点的 Y 坐标映射为正向纹理 V 坐标。
 */
export function mapBedUvY(yMm: number, heightMm: number): number {
  return (yMm + heightMm / 2) / heightMm;
}
