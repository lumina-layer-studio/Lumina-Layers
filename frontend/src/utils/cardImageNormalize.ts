import { rememberDerivedImageSource } from "./sourceFileOrigins";

export const CARD_IMAGE_MAX_EDGE = 4096;
export const CARD_IMAGE_MAX_PIXELS = 20_000_000;
export const CARD_IMAGE_JPEG_QUALITY = 0.95;

const PASSTHROUGH_EXTENSIONS = new Set([
  ".3fr",
  ".arw",
  ".cr2",
  ".cr3",
  ".dng",
  ".erf",
  ".heic",
  ".heif",
  ".kdc",
  ".mdc",
  ".mos",
  ".mrw",
  ".nef",
  ".nrw",
  ".orf",
  ".pef",
  ".raf",
  ".raw",
  ".rw2",
  ".rwl",
  ".sr2",
  ".srf",
  ".srw",
  ".svg",
  ".tif",
  ".tiff",
  ".x3f",
]);

const PASSTHROUGH_MIME_TYPES = new Set([
  "image/heic",
  "image/heic-sequence",
  "image/heif",
  "image/heif-sequence",
  "image/svg+xml",
  "image/tiff",
  "image/x-adobe-dng",
  "image/x-canon-cr2",
  "image/x-canon-cr3",
  "image/x-fuji-raf",
  "image/x-nikon-nef",
  "image/x-olympus-orf",
  "image/x-panasonic-rw2",
  "image/x-pentax-pef",
  "image/x-raw",
  "image/x-samsung-srw",
  "image/x-sony-arw",
  "image/x-tiff",
]);

function getLowerExtension(filename: string): string {
  const dotIndex = filename.lastIndexOf(".");
  return dotIndex >= 0 ? filename.slice(dotIndex).toLowerCase() : "";
}

/**
 * Return true when a card image format is not reliably browser-decodable
 * (RAW/HEIC/HEIF/TIFF/SVG) and must pass through untouched.
 */
export function isPassthroughCardImage(file: File | null | undefined): boolean {
  if (!file) {
    return false;
  }
  const ext = getLowerExtension(file.name || "");
  if (PASSTHROUGH_EXTENSIONS.has(ext)) {
    return true;
  }
  const mediaType = (file.type || "").split(";", 1)[0].trim().toLowerCase();
  if (!mediaType) {
    return false;
  }
  return PASSTHROUGH_MIME_TYPES.has(mediaType);
}

/**
 * Compute target dimensions when an image exceeds maxEdge or maxPixels.
 * Returns null when the image is already within limits (no resize needed).
 */
export function computeCardImageTargetSize(
  width: number,
  height: number,
  maxEdge: number = CARD_IMAGE_MAX_EDGE,
  maxPixels: number = CARD_IMAGE_MAX_PIXELS,
): { width: number; height: number } | null {
  if (
    !Number.isFinite(width) ||
    !Number.isFinite(height) ||
    width <= 0 ||
    height <= 0
  ) {
    return null;
  }
  const longestEdge = Math.max(width, height);
  const totalPixels = width * height;
  if (longestEdge <= maxEdge && totalPixels <= maxPixels) {
    return null;
  }

  let targetWidth = width;
  let targetHeight = height;
  if (longestEdge > maxEdge) {
    const edgeScale = maxEdge / longestEdge;
    targetWidth = Math.max(1, Math.min(maxEdge, Math.round(width * edgeScale)));
    targetHeight = Math.max(1, Math.min(maxEdge, Math.round(height * edgeScale)));
  }

  if (targetWidth * targetHeight > maxPixels) {
    const pixelScale = Math.sqrt(maxPixels / (targetWidth * targetHeight));
    targetWidth = Math.max(1, Math.floor(targetWidth * pixelScale));
    targetHeight = Math.max(1, Math.floor(targetHeight * pixelScale));
  }

  return { width: targetWidth, height: targetHeight };
}

/**
 * Build a .jpg filename preserving the original filename stem.
 */
export function buildNormalizedJpegFilename(originalName: string): string {
  const trimmed = (originalName || "").trim();
  if (!trimmed) {
    return "card-image.jpg";
  }
  const dotIndex = trimmed.lastIndexOf(".");
  const stem = dotIndex > 0 ? trimmed.slice(0, dotIndex) : trimmed;
  return `${stem}.jpg`;
}

type DecodedImageHandle = {
  source: CanvasImageSource;
  width: number;
  height: number;
  cleanup: () => void;
};

type Canvas2DContext =
  | CanvasRenderingContext2D
  | OffscreenCanvasRenderingContext2D;

function getSrgb2DContext(
  canvas: HTMLCanvasElement | OffscreenCanvas,
): Canvas2DContext | null {
  try {
    const ctx = canvas.getContext("2d", {
      colorSpace: "srgb",
    } as CanvasRenderingContext2DSettings);
    if (ctx) {
      return ctx as Canvas2DContext;
    }
  } catch {
    // Fall back to default 2D context when colorSpace option is unsupported.
  }
  return canvas.getContext("2d") as Canvas2DContext | null;
}

function canCreate2DCanvas(): boolean {
  if (typeof document !== "undefined") {
    try {
      const probe = document.createElement("canvas");
      const ctx = probe.getContext("2d");
      if (ctx) {
        return true;
      }
    } catch {
      // Ignore probe error and check OffscreenCanvas below.
    }
  }
  if (typeof OffscreenCanvas !== "undefined") {
    try {
      const probe = new OffscreenCanvas(1, 1);
      return Boolean(probe.getContext("2d"));
    } catch {
      return false;
    }
  }
  return false;
}

async function decodeWithImageElement(
  file: File,
): Promise<DecodedImageHandle> {
  if (
    typeof Image === "undefined" ||
    typeof URL === "undefined" ||
    typeof URL.createObjectURL !== "function"
  ) {
    throw new Error("Image decoding is unavailable");
  }
  const objectUrl = URL.createObjectURL(file);
  try {
    const image = await new Promise<HTMLImageElement>((resolve, reject) => {
      const el = new Image();
      el.onload = () => resolve(el);
      el.onerror = () => reject(new Error("Failed to decode image"));
      el.src = objectUrl;
    });
    return {
      source: image,
      width: image.naturalWidth || image.width,
      height: image.naturalHeight || image.height,
      cleanup: () => {
        URL.revokeObjectURL(objectUrl);
      },
    };
  } catch (err) {
    URL.revokeObjectURL(objectUrl);
    throw err;
  }
}

async function decodeImageForNormalization(
  file: File,
): Promise<DecodedImageHandle> {
  if (typeof createImageBitmap === "function") {
    let bitmap: ImageBitmap | null = null;
    try {
      bitmap = await createImageBitmap(file, {
        imageOrientation: "from-image",
      });
    } catch (err) {
      if (err instanceof TypeError) {
        try {
          bitmap = await createImageBitmap(file);
        } catch (fallbackErr) {
          if (fallbackErr instanceof TypeError) {
            return decodeWithImageElement(file);
          }
          throw fallbackErr;
        }
      } else {
        throw err;
      }
    }
    const ownedBitmap = bitmap;
    return {
      source: ownedBitmap,
      width: ownedBitmap.width,
      height: ownedBitmap.height,
      cleanup: () => {
        if (typeof ownedBitmap.close === "function") {
          ownedBitmap.close();
        }
      },
    };
  }
  return decodeWithImageElement(file);
}

async function renderScaledJpegBlob(
  source: CanvasImageSource,
  targetWidth: number,
  targetHeight: number,
  jpegQuality: number,
): Promise<Blob | null> {
  if (typeof document !== "undefined") {
    const canvas = document.createElement("canvas");
    canvas.width = targetWidth;
    canvas.height = targetHeight;
    try {
      const ctx = getSrgb2DContext(canvas);
      if (!ctx) {
        return null;
      }
      ctx.imageSmoothingEnabled = true;
      ctx.imageSmoothingQuality = "high";
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, targetWidth, targetHeight);
      ctx.drawImage(source, 0, 0, targetWidth, targetHeight);
      return await new Promise<Blob | null>((resolve) => {
        canvas.toBlob((blob) => resolve(blob), "image/jpeg", jpegQuality);
      });
    } finally {
      canvas.width = 0;
      canvas.height = 0;
    }
  }

  if (typeof OffscreenCanvas !== "undefined") {
    const canvas = new OffscreenCanvas(targetWidth, targetHeight);
    try {
      const ctx = getSrgb2DContext(canvas);
      if (!ctx) {
        return null;
      }
      ctx.imageSmoothingEnabled = true;
      ctx.imageSmoothingQuality = "high";
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, targetWidth, targetHeight);
      ctx.drawImage(source, 0, 0, targetWidth, targetHeight);
      return await canvas.convertToBlob({
        type: "image/jpeg",
        quality: jpegQuality,
      });
    } finally {
      canvas.width = 0;
      canvas.height = 0;
    }
  }

  return null;
}

export interface NormalizeCardImageOptions {
  maxEdge?: number;
  maxPixels?: number;
  jpegQuality?: number;
}

/**
 * Downscale oversized browser-decodable card photos so preview coordinates
 * match the uploaded image 1:1 while avoiding Pillow decompression bombs.
 *
 * - Normal-resolution images (max(w, h) <= 4096 && w * h <= 20_000_000) and
 *   non-browser-decodable formats (RAW/HEIC/HEIF/TIFF/SVG) pass through
 *   untouched with zero re-encoding.
 * - Oversized images are scaled proportionally to maxEdge (4096 px) in sRGB
 *   and exported as JPEG (quality 0.95) keeping the original filename stem.
 * - Browser decode / allocation failures silently fall back to the original
 *   file so the backend can return a clean HTTP 413 response.
 */
export async function normalizeCardImageFile(
  file: File,
  options: NormalizeCardImageOptions = {},
): Promise<File> {
  if (isPassthroughCardImage(file) || !canCreate2DCanvas()) {
    return file;
  }

  const maxEdge = options.maxEdge ?? CARD_IMAGE_MAX_EDGE;
  const maxPixels = options.maxPixels ?? CARD_IMAGE_MAX_PIXELS;
  const jpegQuality = options.jpegQuality ?? CARD_IMAGE_JPEG_QUALITY;

  let decoded: DecodedImageHandle | null = null;
  try {
    decoded = await decodeImageForNormalization(file);
    const targetSize = computeCardImageTargetSize(
      decoded.width,
      decoded.height,
      maxEdge,
      maxPixels,
    );
    if (!targetSize) {
      return file;
    }
    const blob = await renderScaledJpegBlob(
      decoded.source,
      targetSize.width,
      targetSize.height,
      jpegQuality,
    );
    if (!blob || blob.size === 0) {
      return file;
    }
    const normalizedFile = new File(
      [blob],
      buildNormalizedJpegFilename(file.name),
      {
        type: "image/jpeg",
        lastModified: file.lastModified,
      },
    );
    rememberDerivedImageSource(normalizedFile, file);
    return normalizedFile;
  } catch {
    return file;
  } finally {
    decoded?.cleanup();
  }
}
