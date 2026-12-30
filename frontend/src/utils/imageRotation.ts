import { rememberDerivedImageSource } from "./sourceFileOrigins";

export type ImageRotationDegrees = 90 | 180 | 270;
export const SVG_ROTATION_MODEL_VERSION = 1;

export interface SvgImageRotation {
  readonly source: File;
  readonly degrees: 0 | ImageRotationDegrees;
  readonly width: number;
  readonly height: number;
}

// File bytes are immutable. History owns the files; this association does not
// keep abandoned documents alive or infer provenance from untrusted SVG markup.
const svgRotations = new WeakMap<File, SvgImageRotation>();

export function getSvgImageRotation(file: File | null): SvgImageRotation | null {
  return file ? svgRotations.get(file) ?? null : null;
}

const SVG_MIME_TYPE = "image/svg+xml";

const normalizeImageRotationDegrees = (degrees: ImageRotationDegrees): ImageRotationDegrees => {
  if (degrees === 90 || degrees === 180 || degrees === 270) {
    return degrees;
  }
  return 90;
};

export function resolveRotatedImageSize(
  width: number,
  height: number,
  degrees: ImageRotationDegrees,
): { width: number; height: number } {
  const normalized = normalizeImageRotationDegrees(degrees);
  return normalized === 180
    ? { width, height }
    : { width: height, height: width };
}

export function drawRotatedImageToCanvas(
  context: CanvasRenderingContext2D,
  image: CanvasImageSource,
  width: number,
  height: number,
  degrees: ImageRotationDegrees,
): void {
  const normalized = normalizeImageRotationDegrees(degrees);
  if (normalized === 90) {
    context.translate(height, 0);
    context.rotate(Math.PI / 2);
  } else if (normalized === 180) {
    context.translate(width, height);
    context.rotate(Math.PI);
  } else {
    context.translate(0, width);
    context.rotate((3 * Math.PI) / 2);
  }
  context.drawImage(image, 0, 0, width, height);
}

export function isSvgImageFile(file: File | null | undefined): boolean {
  if (!file) {
    return false;
  }
  const mediaType = file.type?.split(";", 1)[0].trim().toLowerCase();
  return mediaType === SVG_MIME_TYPE || file.name.toLowerCase().endsWith(".svg");
}

function loadImage(sourceUrl: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error("Unable to load image for rotation"));
    image.src = sourceUrl;
  });
}

function canvasToBlob(canvas: HTMLCanvasElement): Promise<Blob> {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (blob?.size) {
        resolve(blob);
        return;
      }
      reject(new Error("Unable to export rotated image"));
    }, "image/png");
  });
}

function escapeXmlAttribute(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function svgRotationTransform(
  degrees: ImageRotationDegrees,
  width: number,
  height: number,
): string {
  const normalized = normalizeImageRotationDegrees(degrees);
  if (normalized === 90) {
    return `matrix(0 1 -1 0 ${height} 0)`;
  }
  if (normalized === 180) {
    return `matrix(-1 0 0 -1 ${width} ${height})`;
  }
  return `matrix(0 -1 1 0 0 ${width})`;
}

function parseSvgViewBox(
  viewBox: string | null,
  fallbackWidth: number,
  fallbackHeight: number,
): { minX: number; minY: number; width: number; height: number } {
  const fallback = { minX: 0, minY: 0, width: fallbackWidth, height: fallbackHeight };
  if (!viewBox) {
    return fallback;
  }
  const parts = viewBox
    .trim()
    .split(/[\s,]+/)
    .map(Number);
  if (parts.length !== 4 || parts.some((part) => !Number.isFinite(part))) {
    return fallback;
  }
  const [minX, minY, width, height] = parts;
  if (width <= 0 || height <= 0) {
    return fallback;
  }
  return { minX, minY, width, height };
}

function getSvgAttribute(root: Element, name: string): string | null {
  const value = root.getAttribute(name);
  return value && value.trim().length > 0 ? value.trim() : null;
}

function absoluteSvgLengthInPixels(value: string | null): number | null {
  const match = value?.match(/^([+]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)(px|in|cm|mm|q|pt|pc)?$/i);
  if (!match) return null;
  const units: Record<string, number> = { px: 1, in: 96, cm: 96 / 2.54, mm: 96 / 25.4, q: 96 / 101.6, pt: 96 / 72, pc: 16 };
  const pixels = Number(match[1]) * units[(match[2] ?? "px").toLowerCase()];
  return Number.isFinite(pixels) && pixels > 0 ? pixels : null;
}

function serializeSvgAttributes(root: Element): string {
  const blocked = new Set(["x", "y", "width", "height", "viewbox", "preserveaspectratio"]);
  const attrs: string[] = [];
  for (const attr of Array.from(root.attributes)) {
    if (blocked.has(attr.name.toLowerCase())) {
      continue;
    }
    attrs.push(`${attr.name}="${escapeXmlAttribute(attr.value)}"`);
  }
  return attrs.join(" ");
}

const FAST_SVG_SLICE_MIN_CHARS = 8_192;

function trySliceLargeSvgRoot(source: string): { openTag: string; innerMarkup: string } | null {
  const len = source.length;
  let index = source.charCodeAt(0) === 0xfeff ? 1 : 0;
  while (index < len) {
    while (index < len && /\s/.test(source[index])) index += 1;
    if (source.startsWith("<?", index)) {
      const end = source.indexOf("?>", index + 2);
      if (end < 0) return null;
      index = end + 2;
      continue;
    }
    if (source.startsWith("<!--", index)) {
      const end = source.indexOf("-->", index + 4);
      if (end < 0) return null;
      index = end + 3;
      continue;
    }
    break;
  }
  if (!source.startsWith("<svg", index)) return null;
  const afterName = source[index + 4];
  if (afterName !== ">" && !/\s/.test(afterName ?? "")) return null;

  let openTagEnd = -1;
  let quote: string | null = null;
  for (let pos = index + 4; pos < len; pos += 1) {
    const ch = source[pos];
    if (quote !== null) {
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === "<") {
      return null;
    } else if (ch === ">") {
      if (source[pos - 1] === "/") return null;
      openTagEnd = pos;
      break;
    }
  }
  if (openTagEnd < 0) return null;

  let end = len;
  while (end > openTagEnd + 1 && /\s/.test(source[end - 1])) end -= 1;
  const closeTagStart = end - 6;
  if (closeTagStart < openTagEnd + 1 || source.slice(closeTagStart, end) !== "</svg>") {
    return null;
  }
  const innerMarkup = source.slice(openTagEnd + 1, closeTagStart);
  if (
    innerMarkup.includes("</svg")
    || innerMarkup.includes("<!DOCTYPE")
    || innerMarkup.includes("<!ENTITY")
  ) {
    return null;
  }
  return { openTag: source.slice(index, openTagEnd + 1), innerMarkup };
}

async function renderSvgRotation(file: File, degrees: ImageRotationDegrees): Promise<{ file: File; rotation: SvgImageRotation }> {
  const source = await file.text();
  const sliced = source.length >= FAST_SVG_SLICE_MIN_CHARS ? trySliceLargeSvgRoot(source) : null;
  const document = new DOMParser().parseFromString(
    sliced ? `${sliced.openTag}</svg>` : source,
    SVG_MIME_TYPE,
  );
  const parseError = document.querySelector("parsererror");
  const root = document.documentElement;
  if (parseError || root.localName !== "svg" || (root.namespaceURI !== null && root.namespaceURI !== "http://www.w3.org/2000/svg")) {
    throw new Error("Invalid SVG for rotation");
  }
  const bodyMarkup = sliced ? sliced.innerMarkup : root.innerHTML;

  const sourceViewBox = getSvgAttribute(root, "viewBox");
  const pixelWidth = absoluteSvgLengthInPixels(getSvgAttribute(root, "width"));
  const pixelHeight = absoluteSvgLengthInPixels(getSvgAttribute(root, "height"));
  // Absolute lengths define the external viewport, independent of the viewBox.
  // One unspecified/relative side uses the intrinsic ratio when available;
  // without a viewBox, the standalone image default supplies that side.
  const parsedViewBox = parseSvgViewBox(sourceViewBox, pixelWidth ?? 300, pixelHeight ?? 150);
  const originalViewBox = sourceViewBox ?? `${parsedViewBox.minX} ${parsedViewBox.minY} ${parsedViewBox.width} ${parsedViewBox.height}`;
  const pixels = {
    width: pixelWidth ?? (sourceViewBox && pixelHeight !== null
      ? pixelHeight * (parsedViewBox.width / parsedViewBox.height) : parsedViewBox.width),
    height: pixelHeight ?? (sourceViewBox && pixelWidth !== null
      ? pixelWidth * (parsedViewBox.height / parsedViewBox.width) : parsedViewBox.height),
  };
  if (![pixels.width, pixels.height].every(value => Number.isFinite(value) && value > 0)) {
    throw new Error("Invalid SVG viewport for rotation");
  }
  const rotatedPixels = resolveRotatedImageSize(pixels.width, pixels.height, degrees);
  const aspectRatio = getSvgAttribute(root, "preserveAspectRatio") ?? "xMidYMid meet";
  const originalAttributes = serializeSvgAttributes(root);
  // Rotate the complete viewport, not just its viewBox. Keeping the original
  // viewBox mapping inside avoids adding a clip through its letterbox margins.
  const rotatedSource = `<svg xmlns="http://www.w3.org/2000/svg" width="${rotatedPixels.width}" height="${rotatedPixels.height}" viewBox="0 0 ${rotatedPixels.width} ${rotatedPixels.height}">
  <g transform="${escapeXmlAttribute(svgRotationTransform(degrees, pixels.width, pixels.height))}">
    <svg ${originalAttributes} x="0" y="0" width="${pixels.width}" height="${pixels.height}" viewBox="${escapeXmlAttribute(originalViewBox)}" preserveAspectRatio="${escapeXmlAttribute(aspectRatio)}">
      ${bodyMarkup}
    </svg>
  </g>
</svg>
`;
  const baseName = file.name.replace(/\.svg$/i, "") || "image";
  return {
    file: new File([rotatedSource], `${baseName}_rotated_${degrees}.svg`, { type: SVG_MIME_TYPE }),
    rotation: Object.freeze({ source: file, degrees, ...rotatedPixels }),
  };
}

function equivalentXml(actual: string, expected: string): boolean {
  const parser = new DOMParser();
  const a = parser.parseFromString(actual, SVG_MIME_TYPE);
  const b = parser.parseFromString(expected, SVG_MIME_TYPE);
  if (a.querySelector("parsererror") || b.querySelector("parsererror")) return false;
  const attributes = (element: Element) => Array.from(element.attributes, attr =>
    [attr.namespaceURI ?? "", attr.localName, attr.value],
  ).filter(([namespace]) => namespace !== "http://www.w3.org/2000/xmlns/")
    .sort((left, right) => JSON.stringify(left).localeCompare(JSON.stringify(right)));
  const same = (left: Node, right: Node): boolean => {
    if (left.nodeType !== right.nodeType || left.nodeValue !== right.nodeValue) return false;
    if (left instanceof Element && right instanceof Element
      && (left.namespaceURI !== right.namespaceURI || left.localName !== right.localName
        || JSON.stringify(attributes(left)) !== JSON.stringify(attributes(right)))) return false;
    return left.childNodes.length === right.childNodes.length
      && Array.from(left.childNodes).every((child, index) => same(child, right.childNodes[index]));
  };
  return same(a.documentElement, b.documentElement);
}

async function rotateSvgFile(file: File, degrees: ImageRotationDegrees): Promise<File> {
  const previous = svgRotations.get(file);
  const source = previous?.source ?? file;
  const net = ((previous?.degrees ?? 0) + normalizeImageRotationDegrees(degrees)) % 360 as SvgImageRotation["degrees"];
  if (net === 0) return source;
  const rendered = await renderSvgRotation(source, net);
  svgRotations.set(rendered.file, rendered.rotation);
  if (!svgRotations.has(source)) {
    const size = resolveRotatedImageSize(rendered.rotation.width, rendered.rotation.height, net);
    svgRotations.set(source, Object.freeze({ source, degrees: 0, ...size }));
  }
  rememberDerivedImageSource(rendered.file, file);
  return rendered.file;
}

/** Restore explicit project provenance only when it reproduces the saved image. */
export async function restoreSvgImageRotation(
  file: File, source: File, degrees: ImageRotationDegrees,
): Promise<void> {
  if (!isSvgImageFile(file) || !isSvgImageFile(source) || ![90, 180, 270].includes(degrees)) {
    throw new Error("Invalid SVG rotation source");
  }
  const rendered = await renderSvgRotation(source, degrees);
  const [saved, expected] = await Promise.all([file.arrayBuffer(), rendered.file.arrayBuffer()]);
  const actualBytes = new Uint8Array(saved);
  const expectedBytes = new Uint8Array(expected);
  if (actualBytes.length !== expectedBytes.length || actualBytes.some((value, index) => value !== expectedBytes[index])) {
    // Attribute order and empty-element syntax differ between XML serializers.
    // Compare the expanded XML tree, retaining all text and drawing order.
    if (!equivalentXml(await file.text(), await rendered.file.text())) {
      throw new Error("SVG rotation source does not match the saved image");
    }
  }
  svgRotations.set(file, rendered.rotation);
  const size = resolveRotatedImageSize(rendered.rotation.width, rendered.rotation.height, degrees);
  svgRotations.set(source, Object.freeze({ source, degrees: 0, ...size }));
}

/** The server crops the unrotated source. Map the selection back before upload. */
export function sourceCropRect(
  { width: w, height: h }: { width: number; height: number },
  { x, y, width, height }: { x: number; y: number; width: number; height: number },
  degrees: ImageRotationDegrees,
) {
  switch (degrees) {
    case 90: return { x: y, y: h - x - width, width: height, height: width };
    case 180: return { x: w - x - width, y: h - y - height, width, height };
    case 270: return { x: w - y - height, y: x, width: height, height: width };
  }
}

export async function renderRasterPng(
  sourceUrl: string,
  degrees: 0 | ImageRotationDegrees,
  crop?: { x: number; y: number; width: number; height: number },
): Promise<Blob> {
  const image = await loadImage(sourceUrl);
  const width = image.naturalWidth || image.width;
  const height = image.naturalHeight || image.height;
  if (!width || !height) throw new Error("Invalid image size");

  const size = crop ?? (degrees ? resolveRotatedImageSize(width, height, degrees) : { width, height });
  const canvas = document.createElement("canvas");
  canvas.width = size.width;
  canvas.height = size.height;
  const context = canvas.getContext("2d");
  if (!context) throw new Error("Canvas 2D context is unavailable");

  // Cropper reports pixels relative to the rotated canvas. Clip at output size.
  if (crop) context.translate(-crop.x, -crop.y);
  if (degrees) drawRotatedImageToCanvas(context, image, width, height, degrees);
  else context.drawImage(image, 0, 0, width, height);
  return canvasToBlob(canvas);
}

async function rotateRasterImageFile(
  file: File,
  sourceUrl: string,
  degrees: ImageRotationDegrees,
): Promise<File> {
  const blob = await renderRasterPng(sourceUrl, degrees);
  const baseName = file.name.replace(/\.[^.]+$/, "") || "image";
  return new File([blob], `${baseName}_rotated_${degrees}.png`, {
    type: "image/png",
    lastModified: Date.now(),
  });
}

export async function rotateImageFile(
  file: File,
  sourceUrl: string,
  degrees: ImageRotationDegrees,
): Promise<File> {
  if (isSvgImageFile(file)) {
    return rotateSvgFile(file, degrees);
  }
  return rotateRasterImageFile(file, sourceUrl, degrees);
}
