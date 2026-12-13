// UI primitives describe gesture boundaries without importing an application store.
let gesture: symbol | null = null;
export function currentDocumentGesture() { return gesture; }
const pending = new Set<() => void>();
let frame: number | undefined;

export function flushDocumentGesture() {
  if (!pending.size) return;
  if (frame !== undefined) cancelAnimationFrame(frame);
  frame = undefined;
  const callbacks = [...pending];
  pending.clear();
  for (const callback of callbacks) callback();
}

export function publishOnGestureFrame(callback: () => void) {
  pending.add(callback);
  frame ??= requestAnimationFrame(flushDocumentGesture);
}

export function beginDocumentGesture(): () => void {
  flushDocumentGesture();
  const own = Symbol("document gesture");
  gesture = own;
  return () => {
    if (gesture !== own) return;
    gesture = null;
    flushDocumentGesture();
  };
}
