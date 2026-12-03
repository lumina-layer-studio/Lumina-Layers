import apiClient from "./client";

interface SidewallPayload {
  session_id: string;
  editor_content_revision: number;
  encoding: "base64+zlib";
  atlas_width: number;
  atlas_height: number;
  grid_width: number;
  grid_height: number;
  layer_count: number;
  layer_height_mm: number;
  optical_thickness_mm: number;
  backing_slot: number;
  backing_rgba: [number, number, number, number];
  rgba: string;
  recipe_colors?: string[];
  cell_indices?: string;
}

export interface ReliefWallLayers extends Omit<SidewallPayload, "encoding" | "rgba" | "cell_indices"> {
  rgba: Uint8Array<ArrayBuffer>;
  cell_indices?: Uint8Array<ArrayBuffer>;
}

async function inflate(encoded: string, length: number): Promise<Uint8Array<ArrayBuffer>> {
  const bytes = Uint8Array.from(atob(encoded), (character) => character.charCodeAt(0));
  const stream = new Response(bytes).body!.pipeThrough(new DecompressionStream("deflate"));
  const decoded = new Uint8Array(await new Response(stream).arrayBuffer());
  if (decoded.length !== length) throw new Error("Invalid sidewall atlas length");
  return decoded;
}

export async function fetchReliefWallLayers(
  sessionId: string, revision: number, backingSlot: number | undefined, signal: AbortSignal,
): Promise<ReliefWallLayers> {
  const { data } = await apiClient.get<SidewallPayload>(
    `/convert/relief-sidewall-layers/${encodeURIComponent(sessionId)}`,
    { params: { editor_content_revision: revision, backing_slot: backingSlot }, signal,
      suppressClientLog: true, suppressErrorTicket: true },
  );
  signal.throwIfAborted();
  const indexed = data.recipe_colors !== undefined;
  if (data.session_id !== sessionId || data.editor_content_revision !== revision
      || (backingSlot !== undefined && data.backing_slot !== backingSlot)
      || data.encoding !== "base64+zlib" || !(data.layer_height_mm > 0) || !(data.optical_thickness_mm > 0)
      || !Array.isArray(data.backing_rgba) || data.backing_rgba.length !== 4
      || !data.backing_rgba.every((channel) => Number.isInteger(channel) && channel >= 0 && channel <= 255)
      || ![data.layer_count, data.atlas_width, data.atlas_height, data.grid_width, data.grid_height]
        .every((value) => Number.isInteger(value) && value > 0)
      || indexed !== Boolean(data.cell_indices)
      || (indexed ? data.recipe_colors?.length !== data.atlas_width || data.atlas_height !== 1
        : data.atlas_width !== data.grid_width || data.atlas_height !== data.grid_height)) {
    throw new Error("Invalid sidewall atlas for this editor revision");
  }
  const [rgba, indices] = await Promise.all([
    inflate(data.rgba, data.atlas_width * data.atlas_height * data.layer_count * 4),
    data.cell_indices ? inflate(data.cell_indices, data.grid_width * data.grid_height) : undefined,
  ]);
  signal.throwIfAborted();
  return { ...data, rgba, cell_indices: indices };
}
