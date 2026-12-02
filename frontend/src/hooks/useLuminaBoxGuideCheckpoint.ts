import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import { restoreGuideCheckpoint, writeGuideCheckpoint, type GuideCheckpoint, type GuideSession, type PendingCapture } from "../api/luminaBoxGuidePersistence";

type Change = (current: GuideCheckpoint) => Pick<GuideCheckpoint, "session" | "pending">;

export function useLuminaBoxGuideCheckpoint(working: RefObject<boolean>, onRestore: (session: GuideSession | null) => void,
  onOwnershipLost: () => void, onError: (message: string) => void) {
  const checkpoint = useRef<GuideCheckpoint>({ ownerCaptureId: null, revision: 0, updatedAt: 0, session: null, pending: null });
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [attempt, setAttempt] = useState(0);
  const [session, setSession] = useState<GuideSession | null>(null);
  const [captureMode, changeMode] = useState<"auto" | "manual">("auto");
  const [generate, changeGenerate] = useState(true);
  const mode = useRef(captureMode);
  const generateRef = useRef(generate);
  const writes = useRef(Promise.resolve());
  const lifetime = useRef(new AbortController());

  useEffect(() => {
    const scope = new AbortController();
    lifetime.current = scope;
    void restoreGuideCheckpoint(scope.signal).then(restored => {
      if (scope.signal.aborted) return;
      checkpoint.current = restored;
      mode.current = restored.session?.captureMode ?? "auto";
      generateRef.current = restored.session?.autoGenerate ?? true;
      changeMode(mode.current);
      changeGenerate(generateRef.current);
      setSession(restored.session);
      onRestore(restored.session);
      setStatus("ready");
    }).catch(() => { if (!scope.signal.aborted) setStatus("error"); });
    return () => scope.abort();
  }, [attempt, onRestore]);

  const retryRestore = useCallback(() => { setStatus("loading"); setAttempt(n => n + 1); }, []);
  const write = useCallback((contents: Change, signal = lifetime.current.signal) => {
    const scope = lifetime.current.signal;
    const task = writes.current.then(async () => {
      scope.throwIfAborted();
      if (status !== "ready") throw new Error("box_guide_storage_failed");
      const next = await writeGuideCheckpoint(checkpoint.current, contents(checkpoint.current), signal);
      scope.throwIfAborted();
      if (!next) {
        checkpoint.current = { ...checkpoint.current, session: null, pending: null };
        setSession(null);
        onOwnershipLost();
        throw new Error("box_guide_session_changed");
      }
      checkpoint.current = next;
      setSession(next.session);
    });
    writes.current = task.catch(() => {});
    return task;
  }, [onOwnershipLost, status]);

  const remember = useCallback((next: GuideSession | null, pending: PendingCapture | null = null, signal?: AbortSignal) =>
    write(() => ({ session: next && { ...next, captureMode: mode.current, autoGenerate: generateRef.current }, pending }), signal), [write]);

  const saveSettings = useCallback(() => {
    if (!checkpoint.current.session && !working.current) return;
    void write(previous => ({ session: previous.session && { ...previous.session, captureMode: mode.current,
      autoGenerate: generateRef.current }, pending: previous.pending })).catch(cause => {
      if (!lifetime.current.signal.aborted) onError(cause.message);
    });
  }, [onError, working, write]);

  const setCaptureMode = useCallback((value: "auto" | "manual") => {
    if (status !== "ready") return;
    mode.current = value;
    changeMode(value);
    saveSettings();
  }, [saveSettings, status]);

  const setGenerate = useCallback((value: boolean) => {
    if (status !== "ready") return;
    generateRef.current = value;
    changeGenerate(value);
    saveSettings();
  }, [saveSettings, status]);

  return { status, retryRestore, session, checkpoint, remember, mode, captureMode, setCaptureMode, generateRef, generate, setGenerate };
}
