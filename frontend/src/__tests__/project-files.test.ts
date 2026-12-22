import "fake-indexeddb/auto";
import { Blob as NodeBlob, resolveObjectURL } from "node:buffer";
import { URL as NodeURL } from "node:url";
import { afterEach, expect, it, vi } from "vitest";
import { downloadBytes, saveProjectFile, type ProjectFileHandle } from "../project/files";
import { createProjectAsset, createProjectSnapshot } from "../project/identity";
import { parseProject, serializeProject } from "../project/archive";

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const snapshot = () => createProjectSnapshot({ name: "File", workflowKinds: ["converter"], documents: [{
  documentId: "converter.main", kind: "converter", schemaVersion: 2,
  payload: {}, inputRevisionIds: [], resourceRefs: [], requiredCapabilities: [],
}] });
function destination() {
  let bytes = new Uint8Array();
  const stream = { write: vi.fn(async (value: Uint8Array) => { bytes = value; }), close: vi.fn().mockResolvedValue(undefined), abort: vi.fn() };
  const handle = { name: "file.lum", createWritable: async () => stream, isSameEntry: async () => false } as unknown as ProjectFileHandle;
  return { handle, stream, read: () => parseProject(bytes) };
}

it("lets a delayed browser download read the complete project archive", async () => {
  const bytes = await serializeProject(snapshot());
  vi.useFakeTimers();
  vi.stubGlobal("Blob", NodeBlob);
  vi.stubGlobal("URL", NodeURL);
  let url = "";
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
    expect(this.download).toBe("File.lum");
    url = this.href;
  });
  try {
    downloadBytes(bytes, "File.lum", "application/zip");
    vi.advanceTimersByTime(5_000);
    const downloaded = resolveObjectURL(url);
    expect(downloaded).toBeDefined();
    expect(new Uint8Array(await downloaded!.arrayBuffer())).toEqual(bytes);
    vi.runAllTimers();
    expect(resolveObjectURL(url)).toBeUndefined();
  } finally {
    if (url) NodeURL.revokeObjectURL(url);
    vi.useRealTimers();
  }
});

it("retains the written file handle when the recent-project database fails", async () => {
  vi.spyOn(indexedDB, "open").mockImplementation(() => { throw new Error("catalog unavailable"); });
  const target = destination();
  const result = await saveProjectFile(snapshot(), null, false, target.handle);
  expect(target.stream.close).toHaveBeenCalledOnce();
  expect((await target.read()).manifest.name).toBe("File");
  expect(result).toMatchObject({ persisted: true, entry: { handle: target.handle, catalogWarning: expect.any(String) } });
});

it("uses an existing PNG cover without waiting for another image decoder", async () => {
  vi.stubGlobal("createImageBitmap", () => new Promise(() => {}));
  const project = snapshot();
  const bytes = Uint8Array.from(atob("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGMwCq34DwADuwH/hxaC9AAAAABJRU5ErkJggg=="), c => c.charCodeAt(0));
  const asset = await createProjectAsset("thumbnail", bytes, "image/png", "thumbnail.png", "resource");
  project.thumbnail = { ...asset, path: "preview/thumbnail.png" };
  project.manifest.thumbnail = { path: "preview/thumbnail.png", sha256: asset.sha256, byteSize: bytes.length, mediaType: "image/png" };
  const target = destination();
  const result = await Promise.race([saveProjectFile(project, null, false, target.handle), new Promise(resolve => setTimeout(() => resolve("hung"), 80))]);
  expect(result).toMatchObject({ persisted: true, entry: { thumbnailDataUrl: expect.stringMatching(/^data:image\/png;base64,/) } });
  expect((await target.read()).thumbnail?.data).toEqual(bytes);
});

it("groups browser open and save pickers under the same project id", async () => {
  const { pickProject, prepareProjectSave } = await import("../project/files");
  const open = vi.fn().mockResolvedValue([]);
  const save = vi.fn().mockRejectedValue(new DOMException("Cancelled", "AbortError"));
  vi.stubGlobal("showOpenFilePicker", open);
  vi.stubGlobal("showSaveFilePicker", save);
  expect(await pickProject()).toBeNull();
  expect(await prepareProjectSave(null, true, "Art")).toBeNull();
  expect(open).toHaveBeenCalledWith(expect.objectContaining({ id: "lumina-project" }));
  expect(save).toHaveBeenCalledWith(expect.objectContaining({ id: "lumina-project", suggestedName: "Art.lum" }));
});

it("retries without the project id only if the browser rejects the option", async () => {
  const { pickProject } = await import("../project/files");
  const open = vi.fn().mockRejectedValueOnce(new TypeError("Unsupported id")).mockResolvedValue([]);
  vi.stubGlobal("showOpenFilePicker", open);
  expect(await pickProject()).toBeNull();
  expect(open).toHaveBeenCalledTimes(2);
  expect(open.mock.calls[1][0]).not.toHaveProperty("id");
});
