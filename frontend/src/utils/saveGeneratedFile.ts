import { downloadBlob } from "./downloadBlob";

export type SavePurpose = "project" | "share-card" | "screenshot" | "svg";
export type SaveOutcome = "saved" | "canceled" | "download-started";
const MAX_GENERATED_FILE_BYTES = 128 * 1024 * 1024;

interface GeneratedFileBridge {
  supportsGeneratedSvgSave?: boolean;
  saveGeneratedFile?: (payload: {
    filename: string;
    purpose: SavePurpose;
    bytes: Uint8Array;
  }) => Promise<{ status: string; code?: string }>;
}

export async function saveGeneratedFile(blob: Blob, filename: string, purpose: SavePurpose): Promise<SaveOutcome> {
  const bridge = (window as unknown as { electronAPI?: GeneratedFileBridge }).electronAPI;
  const tooLarge = blob.size > MAX_GENERATED_FILE_BYTES;
  if (purpose === "svg" && (!bridge?.supportsGeneratedSvgSave || !bridge.saveGeneratedFile || tooLarge)) {
    return downloadBlob(blob, filename);
  }
  if (tooLarge) throw new Error("file_save_too_large");
  if (!bridge) return downloadBlob(blob, filename);
  if (!bridge.saveGeneratedFile) throw new Error("file_save_failed");
  let result;
  try {
    const bytes = new Uint8Array(await blob.arrayBuffer());
    result = await bridge.saveGeneratedFile({ filename, purpose, bytes });
  } catch {
    throw new Error("file_save_failed");
  }
  if (result?.status === "saved" || result?.status === "canceled") return result.status;
  throw new Error(result?.code === "too-large" ? "file_save_too_large" : "file_save_failed");
}
