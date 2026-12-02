import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useGLTF } from "@react-three/drei";
import { clearGuideModel, subscribeGuideModel, releaseGuideModelBytes, restartPendingGuideModel } from "../components/luminaBoxModelAsset";

vi.mock("@react-three/drei", () => ({ useGLTF: { clear: vi.fn() } }));
class ControlledWorker {
  onmessage?: (event: { data: { blob: Blob } | { error: string } | { cancelled: true } }) => void;
  postMessage = vi.fn(({ type }: { type: string }) => {
    if (type === "cancel") this.onmessage?.({ data: { cancelled: true } });
  });
  terminate = vi.fn();
  constructor() { workers.push(this); }
  loaded() { this.onmessage?.({ data: { blob: new Blob(["glb"]) } }); }
}
const workers: ControlledWorker[] = [];
const create = vi.fn(() => "blob:box");
const revoke = vi.fn();
beforeEach(() => {
  workers.length = 0;
  vi.clearAllMocks();
  vi.stubGlobal("URL", class extends URL { static createObjectURL = create; static revokeObjectURL = revoke; });
  vi.stubGlobal("Worker", ControlledWorker);
});
afterEach(() => { clearGuideModel(); vi.unstubAllGlobals(); });

it("retries a 503 and keeps the decoded model across normal camera resets and remounts", async () => {
  const first = subscribeGuideModel();
  await Promise.resolve();
  workers[0].onmessage?.({ data: { error: "BOX model HTTP 503" } });
  await expect(first.promise).rejects.toThrow("503");
  first.release();
  clearGuideModel();
  expect(useGLTF.clear).toHaveBeenCalledWith("/models/lumina-box-v04.glb?normals=creased-30");
  const retry = subscribeGuideModel();
  await Promise.resolve();
  workers[1].loaded();
  expect(await retry.promise).toBe("blob:box");
  releaseGuideModelBytes("blob:box");
  retry.release();
  restartPendingGuideModel();
  const again = subscribeGuideModel();
  expect(await again.promise).toBe("blob:box");
  again.release();
  expect(workers).toHaveLength(2);
  expect(create).toHaveBeenCalledOnce();
  expect(revoke).toHaveBeenCalledOnce();
});

it("terminates a hanging transfer on the last release and ignores its late completion after remount", async () => {
  const a = subscribeGuideModel(), b = subscribeGuideModel();
  const cancelled = expect(b.promise).rejects.toMatchObject({ name: "AbortError" });
  await Promise.resolve();
  const late = workers[0].onmessage;
  a.release();
  expect(workers[0].terminate).not.toHaveBeenCalled();
  b.release();
  await cancelled;
  expect(workers[0].postMessage).toHaveBeenLastCalledWith({ type: "cancel" });
  expect(workers[0].terminate).toHaveBeenCalledOnce();
  const fresh = subscribeGuideModel();
  await Promise.resolve();
  late?.({ data: { blob: new Blob(["obsolete"]) } });
  expect(create).not.toHaveBeenCalled();
  workers[1].loaded();
  expect(await fresh.promise).toBe("blob:box");
  fresh.release();
  expect(revoke).toHaveBeenCalledWith("blob:box");
});

it("restarts a pending transfer in place for every subscriber without publishing the old Blob", async () => {
  const first = subscribeGuideModel(), second = subscribeGuideModel();
  await Promise.resolve();
  restartPendingGuideModel();
  expect(workers[0].terminate).toHaveBeenCalledOnce();
  workers[0].loaded();
  expect(create).not.toHaveBeenCalled();
  workers[1].loaded();
  expect(await Promise.all([first.promise, second.promise])).toEqual(["blob:box", "blob:box"]);
  first.release();
  expect(revoke).not.toHaveBeenCalled();
  second.release();
  expect(revoke).toHaveBeenCalledOnce();
});

it("terminates an unresponsive worker even when its cancel acknowledgement never arrives", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  try {
    const lease = subscribeGuideModel();
    await Promise.resolve();
    workers[0].postMessage.mockImplementation(() => {});
    const cancelled = expect(lease.promise).rejects.toMatchObject({ name: "AbortError" });
    lease.release();
    await cancelled;
    expect(workers[0].terminate).not.toHaveBeenCalled();
    vi.advanceTimersByTime(200);
    expect(workers[0].terminate).toHaveBeenCalledOnce();
  } finally { vi.useRealTimers(); }
});
