import { fitsPlate } from "./document";
import type { createProjectStore } from "./store";
import type { ObjectDocument, SourceAsset } from "./types";
import { isSvgImageFile } from "../utils/imageRotation";
import { uploadImagePreview } from "../api/system";
import { RAW_EXTENSIONS_CONVERTER } from "../stores/converter";

const IMAGE_DECODE_TIMEOUT_MS = 30_000;
const SVG_CSS_DPI = 96;

function parseSvgAbsoluteLengthToPx(raw: string | null): number | null {
  if (!raw) return null;
  const match = /^\s*((?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)\s*(px|in|cm|mm|q|pt|pc)?\s*$/i.exec(raw);
  if (!match) return null;
  const num = Number(match[1]);
  const unit = (match[2] ?? "px").toLowerCase();
  const pxPerUnit: Record<string, number> = {
    px: 1,
    in: SVG_CSS_DPI,
    cm: SVG_CSS_DPI / 2.54,
    mm: SVG_CSS_DPI / 25.4,
    q: SVG_CSS_DPI / 101.6,
    pt: SVG_CSS_DPI / 72,
    pc: 16,
  };
  const value = num * (pxPerUnit[unit] ?? 1);
  return Number.isFinite(value) && value > 0 ? value : null;
}

/** Immutable original bytes, keyed by content; document/history only carry references. */
export class ProjectAssets {
  private readonly files = new Map<string, File>();

  replaceFrom(other: ProjectAssets): void {
    if (other === this) return;
    this.files.clear();
    for (const [id, file] of other.files) this.files.set(id, file);
  }

  has(id: string): boolean {
    return this.files.has(id);
  }

  sizeOf(id: string): number | undefined {
    return this.files.get(id)?.size;
  }

  clone(): ProjectAssets {
    const copy = new ProjectAssets();
    copy.replaceFrom(this);
    return copy;
  }

  get(id: string): File {
    const file = this.files.get(id);
    if (!file) throw new Error(`Missing project asset: ${id}`);
    return file;
  }

  async add(file: File): Promise<string> {
    const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
    const sha256 = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
    if (!this.files.has(sha256)) this.files.set(sha256, file);
    return sha256;
  }
}

export async function readImageDimensions(file: File): Promise<Pick<SourceAsset, "width" | "height" | "viewport">> {
  if (isSvgImageFile(file)) {
    const parsed = new DOMParser().parseFromString(await file.text(), "image/svg+xml");
    if (parsed.querySelector("parsererror") || parsed.documentElement.localName !== "svg") {
      throw new Error(`Invalid SVG: ${file.name}`);
    }
    const explicitWidth = parseSvgAbsoluteLengthToPx(parsed.documentElement.getAttribute("width"));
    const explicitHeight = parseSvgAbsoluteLengthToPx(parsed.documentElement.getAttribute("height"));
    const viewBox = parsed.documentElement.getAttribute("viewBox");
    if (viewBox !== null) {
      const values = viewBox.trim().split(/[\s,]+/).map(Number);
      if (values.length !== 4 || values.some(value => !Number.isFinite(value)) || values[2] <= 0 || values[3] <= 0) {
        throw new Error(`Invalid SVG viewport: ${file.name}`);
      }
      const [x, y, vbWidth, vbHeight] = values;
      if (explicitWidth !== null && explicitHeight !== null) {
        const vbRatio = vbHeight / vbWidth;
        const explicitRatio = explicitHeight / explicitWidth;
        if (Math.abs(explicitRatio - vbRatio) > 1e-6) {
          return { width: explicitWidth, height: explicitHeight, viewport: { x, y, width: vbWidth, height: vbHeight } };
        }
      }
      return { width: vbWidth, height: vbHeight, viewport: { x, y, width: vbWidth, height: vbHeight } };
    }
    if (explicitWidth !== null && explicitHeight !== null) {
      return {
        width: explicitWidth,
        height: explicitHeight,
        viewport: { x: 0, y: 0, width: explicitWidth, height: explicitHeight },
      };
    }
  }
  const extension = file.name.toLowerCase().slice(file.name.lastIndexOf("."));
  if (RAW_EXTENSIONS_CONVERTER.has(extension) || file.type === "image/heic" || file.type === "image/heif") {
    // Only use the preview decoder for dimensions; the project retains original bytes.
    const { width, height } = await uploadImagePreview(file);
    if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
      throw new Error(`Image has no dimensions: ${file.name}`);
    }
    return { width, height };
  }
  const url = URL.createObjectURL(file);
  let image: HTMLImageElement | undefined;
  let timeout: ReturnType<typeof setTimeout> | undefined;
  try {
    image = new Image();
    const decodingImage = image;
    await new Promise<void>((resolve, reject) => {
      timeout = setTimeout(() => reject(new Error(`Image decode timed out: ${file.name}`)), IMAGE_DECODE_TIMEOUT_MS);
      decodingImage.onload = () => resolve();
      decodingImage.onerror = () => reject(new Error(`Cannot decode image: ${file.name}`));
      decodingImage.src = url;
    });
    const { naturalWidth: width, naturalHeight: height } = image;
    if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
      throw new Error(`Image has no dimensions: ${file.name}`);
    }
    return { width, height };
  } finally {
    if (timeout !== undefined) clearTimeout(timeout);
    try {
      if (image) { image.onload = null; image.onerror = null; image.src = ""; }
    } finally {
      URL.revokeObjectURL(url);
    }
  }
}

/** Decode and hash before one atomic import. Existing object sessions are untouched. */
export async function importProjectFiles(
  store: ReturnType<typeof createProjectStore>,
  assets: ProjectAssets,
  files: File[],
  options: {
    widthMm: number;
    dimensions?: typeof readImageDimensions;
    newId?: () => string;
    configureObject?: (object: ObjectDocument) => ObjectDocument;
  },
): Promise<string[]> {
  if (files.length === 0) return [];
  if (!Number.isFinite(options.widthMm) || options.widthMm <= 0) throw new Error("Invalid import width");
  const owner = store.getState();
  const decoded = await Promise.all(files.map(async file => {
    const size = await (options.dimensions ?? readImageDimensions)(file);
    const hash = await assets.add(file);
    return { file, size, hash };
  }));
  // Switching/reopening projects while a file decodes must not import into another document.
  // Edits within the same project are allowed; reopening even the same ID is not.
  const current = store.getState();
  if (current.document.id !== owner.document.id || current.projectEpoch !== owner.projectEpoch) {
    throw new Error("Project changed while importing images");
  }
  const sources: SourceAsset[] = [];
  const objects: ObjectDocument[] = [];
  const knownSources = new Map(current.document.sources.map(source => [source.sha256, source.id]));
  const newId = options.newId ?? (() => crypto.randomUUID());
  for (const { file, size, hash } of decoded) {
    let sourceId = knownSources.get(hash);
    if (!sourceId) {
      sourceId = newId();
      knownSources.set(hash, sourceId);
      sources.push({ id: sourceId, sha256: hash, filename: file.name, mimeType: file.type,
        byteLength: file.size, kind: isSvgImageFile(file) ? "svg" : "raster", ...size });
    }
    const object: ObjectDocument = {
      id: newId(), sourceId, name: file.name, placement: "plate",
      transform: { xMm: current.document.plate.widthMm / 2, yMm: current.document.plate.heightMm / 2,
        widthMm: options.widthMm, heightMm: options.widthMm * size.height / size.width,
        rotationDeg: 0, lockAspectRatio: true },
      outline: { enabled: false, widthMm: 1.5 }, workingImage: { assetId: hash, revision: 0 },
      colorEdits: [], toolDrafts: {}, editorCheckpointAssetId: null,
    };
    if (!fitsPlate(object, current.document.plate)) object.placement = "pending";
    objects.push(options.configureObject ? options.configureObject(object) : object);
  }
  current.execute({ type: "import", sources, objects });
  return objects.map(object => object.id);
}
