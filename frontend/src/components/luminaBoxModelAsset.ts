import { useGLTF } from "@react-three/drei";

const modelUrl = "/models/lumina-box-v04.glb?normals=creased-30";
interface Download {
  promise: Promise<string>;
  resolve(url: string): void;
  reject(reason: unknown): void;
  worker?: Worker;
}
let pending: Download | undefined;
let cached: { url: string; decoded: boolean } | undefined;
let subscribers = 0;

function stopWorker(job: Download) {
  const worker = job.worker;
  job.worker = undefined;
  if (!worker) return;
  // Let an active fetch observe its abort before terminating the worker.
  const finish = () => {
    clearTimeout(deadline);
    worker.onmessage = null;
    worker.onerror = null;
    worker.terminate();
  };
  const deadline = setTimeout(finish, 200);
  worker.onmessage = finish;
  worker.onerror = event => { event.preventDefault(); finish(); };
  try { worker.postMessage({ type: "cancel" }); } catch { finish(); }
}

function startWorker(job: Download) {
  if (pending !== job || job.worker) return;
  try {
    const worker = new Worker(new URL("./luminaBoxModelWorker.ts", import.meta.url), { type: "module" });
    job.worker = worker;
    const finish = (result: { blob: Blob } | { error: string }) => {
      if (pending !== job || job.worker !== worker) return;
      worker.terminate();
      pending = undefined;
      if ("error" in result) { job.reject(new Error(result.error)); return; }
      try {
        cached = { url: URL.createObjectURL(result.blob), decoded: false };
        job.resolve(cached.url);
      } catch (error) { job.reject(error); }
    };
    worker.onmessage = event => finish(event.data);
    worker.onerror = event => { event.preventDefault(); finish({ error: event.message }); };
    worker.postMessage({ type: "load", url: modelUrl });
  } catch (error) {
    job.worker?.terminate();
    pending = undefined;
    job.reject(error);
  }
}

function download() {
  if (cached) return Promise.resolve(cached.url);
  if (!pending) {
    let resolve!: Download["resolve"];
    let reject!: Download["reject"];
    const promise = new Promise<string>((ok, fail) => { resolve = ok; reject = fail; });
    const job: Download = { promise, resolve, reject };
    pending = job;
    // A mount that has already been released needs no network request.
    queueMicrotask(() => startWorker(job));
  }
  return pending.promise;
}

export function subscribeGuideModel() {
  subscribers++;
  let attached = true;
  return {
    promise: download(),
    release() {
      if (!attached) return;
      attached = false;
      subscribers--;
      if (!subscribers && (pending || (cached && !cached.decoded))) clearGuideModel();
    },
  };
}

export function restartPendingGuideModel() {
  const job = pending;
  if (job) { stopWorker(job); startWorker(job); }
}

export function releaseGuideModelBytes(url: string) {
  if (cached?.url === url && !cached.decoded) {
    URL.revokeObjectURL(url);
    cached.decoded = true;
  }
}

export function clearGuideModel() {
  if (pending) {
    const job = pending;
    pending = undefined;
    stopWorker(job);
    job.reject(new DOMException("Download cancelled", "AbortError"));
  }
  if (cached) {
    useGLTF.clear(cached.url);
    if (!cached.decoded) URL.revokeObjectURL(cached.url);
    cached = undefined;
  }
  useGLTF.clear(modelUrl);
}
