// Read the complete housing asset off the render thread before handing a Blob to Three.
let active: AbortController | undefined;
type Command = { type: "load"; url: string } | { type: "cancel" };
self.onmessage = async ({ data }: MessageEvent<Command>) => {
  active?.abort();
  if (data.type === "cancel") {
    self.postMessage({ cancelled: true });
    return;
  }
  const controller = new AbortController();
  active = controller;
  try {
    const response = await fetch(data.url, { signal: controller.signal });
    if (!response.ok) throw new Error(`BOX model HTTP ${response.status}`);
    const blob = await response.blob();
    const header = new DataView(await blob.slice(0, 12).arrayBuffer());
    if (header.getUint32(0, true) !== 0x46546c67 || header.getUint32(4, true) !== 2 || header.getUint32(8, true) !== blob.size) {
      throw new Error("Invalid BOX model");
    }
    if (!controller.signal.aborted) self.postMessage({ blob });
  } catch (error) {
    if (!controller.signal.aborted) self.postMessage({ error: error instanceof Error ? error.message : "BOX model unavailable" });
  } finally {
    if (active === controller) active = undefined;
  }
};

export {};
