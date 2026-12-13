import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createRandomUuid } from "../utils/randomId";
import { deleteBackedGradientDataset, getBoxReflectanceWarning, listBackedGradientDatasets,
  saveBackedGradientCapture, type BackedGradientCaptureRequest, type BoxReflectanceWarning } from "../api/luminaBoxBackedGradient";
import { BoxGuideReader, boxGuideDelay } from "../api/luminaBoxGuided";
import { boxGuideCardKey, buildBoxGuideSteps, isBoxGuideStepCurrent, type BoxGuideStep, type GuideSession } from "../api/luminaBoxGuidePlan";
import { BoxProfileWarning, type BoxProfileRetry } from "../api/luminaBoxProfile";
import { useI18n } from "../i18n/context";
import { finishGuideProfiles, type GuideOutcome } from "../api/luminaBoxGuideFit";
import { measureAlignedPatch } from "../api/luminaBoxGuideSampling";
import type { LuminaBoxMaterialDataset } from "../api/luminaBoxMaterials";
import type { LuminaBoxMeasurement } from "../api/luminaBoxSerial";
import { useLuminaBoxGuidedSerialStore } from "../stores/luminaBoxGuidedSerialStore";
import { routeBackedGradientMeasurement } from "../utils/luminaBoxBackedGradientCapture";

export type BoxGuidePhase = "idle" | "connecting" | "placing" | "moving" | "sampling" | "saving"
  | "saved" | "generating" | "warming" | "confirm" | "manual" | "paused" | "done" | "error";

const PREFS_KEY = "lumina-box-guide-preferences-v1";
let guideOwners = 0;

function retainGuidePort(): () => void {
  guideOwners += 1;
  return () => {
    guideOwners -= 1;
    if (guideOwners !== 0) return;
    // React can replace effects in the same commit. Release after the commit
    // only when the guide has actually departed.
    queueMicrotask(() => {
      if (guideOwners === 0) void useLuminaBoxGuidedSerialStore.getState().disconnect();
    });
  };
}

function loadGuidePreferences(): { captureMode: "auto" | "manual"; generate: boolean } {
  try {
    const parsed = JSON.parse(localStorage.getItem(PREFS_KEY) ?? "null") as { captureMode?: unknown; generate?: unknown } | null;
    return {
      captureMode: parsed?.captureMode === "manual" ? "manual" : "auto",
      generate: parsed?.generate === false ? false : true,
    };
  } catch {
    return { captureMode: "auto", generate: true };
  }
}

function saveGuidePreferences(captureMode: "auto" | "manual", generate: boolean) {
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify({ captureMode, generate }));
  } catch { /* Best effort. */ }
}

type CaptureIssue = {
  warning: BoxReflectanceWarning;
  capture: BackedGradientCaptureRequest;
  datasetId: string;
  revision: number;
};

export function useLuminaBoxGuided() {
  const { t } = useI18n();
  const serialStatus = useLuminaBoxGuidedSerialStore(state => state.status);
  const boot = useLuminaBoxGuidedSerialStore(state => state.panelFrame?.boot ?? null);
  const [initialPrefs] = useState(loadGuidePreferences);
  const [captureMode, changeCaptureMode] = useState<"auto" | "manual">(initialPrefs.captureMode);
  const [generate, changeGenerate] = useState(initialPrefs.generate);
  const mode = useRef(captureMode);
  const generateRef = useRef(generate);

  const [session, setSessionState] = useState<GuideSession | null>(null);
  const sessionRef = useRef<GuideSession | null>(null);
  const setSession = useCallback((next: GuideSession | null) => {
    sessionRef.current = next;
    setSessionState(next);
  }, []);

  const [completedIds, setCompletedIds] = useState<string[]>([]);
  const [outcome, setOutcome] = useState<GuideOutcome>("readings");
  const [datasets, setDatasets] = useState<LuminaBoxMaterialDataset[]>([]);
  const [datasetId, setDatasetId] = useState("");
  const [phase, setPhase] = useState<BoxGuidePhase>("idle");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reflectanceIssue, setReflectanceIssue] = useState<CaptureIssue | BoxProfileWarning | null>(null);
  const [sampleCount, setSampleCount] = useState(0);
  const [displayedStep, setDisplayedStep] = useState<BoxGuideStep | undefined>();
  const [usbBusy, setUsbBusy] = useState(false);
  const [monitorEnabled, setMonitorEnabled] = useState(true);
  const [monitorAttempt, setMonitorAttempt] = useState(0);
  const [manualRequested, setManualRequested] = useState(false);

  const accepting = useRef(false);
  const [acceptingConfirmation, setAcceptingConfirmation] = useState(false);
  const confirmation = useRef(0);
  const usbTasks = useRef<Promise<void>>(Promise.resolve());
  const manualRequestedRef = useRef(manualRequested);

  const [loading, setLoading] = useState(true);
  const active = useRef<AbortController | null>(null);
  const working = useRef(false);
  const mounted = useRef(false);

  const setCaptureMode = useCallback((value: "auto" | "manual") => {
    mode.current = value;
    changeCaptureMode(value);
    saveGuidePreferences(value, generateRef.current);
  }, []);

  const setGenerate = useCallback((value: boolean) => {
    generateRef.current = value;
    changeGenerate(value);
    saveGuidePreferences(mode.current, value);
  }, []);

  const exclusive = useCallback(<T,>(signal: AbortSignal, operation: () => Promise<T>): Promise<T> => {
    const task = usbTasks.current.then(async () => {
      if (signal.aborted) throw new DOMException("Aborted", "AbortError");
      if (mounted.current) setUsbBusy(true);
      try { await boxGuideDelay(240, signal); return await operation(); }
      finally { if (mounted.current) setUsbBusy(false); }
    });
    usbTasks.current = task.then(() => undefined, () => undefined);
    return task;
  }, []);

  useEffect(() => {
    if (busy || !monitorEnabled || serialStatus !== "connected" || !boot) return;
    const controller = new AbortController();
    void exclusive(controller.signal, () => new BoxGuideReader(useLuminaBoxGuidedSerialStore).startLive(controller.signal))
      .catch((cause) => {
        if (!controller.signal.aborted && mounted.current) setError(cause instanceof Error ? cause.message : "box_guide_usb_timeout");
      });
    return () => controller.abort();
    // USB setup runs once per connection or explicit return from manual control.
  }, [boot, serialStatus, busy, monitorEnabled, monitorAttempt, exclusive]);

  const updatePhase = useCallback((next: BoxGuidePhase) => {
    if (mounted.current) setPhase((prev) => (prev === next ? prev : next));
  }, []);

  const revision = useRef(0);
  const runRevision = useRef(0);
  const refresh = useCallback(async () => {
    const ticket = ++revision.current;
    setLoading(true);
    try {
      const all = (await listBackedGradientDatasets()) as LuminaBoxMaterialDataset[];
      if (!mounted.current || ticket !== revision.current) return;
      const available = all.filter((item) => item.workflow?.kind === "material" || item.workflow?.kind === "backing_material");
      setDatasets(available);
      setDatasetId((previous) => available.some((item) => item.dataset_id === previous) ? previous : available[0]?.dataset_id ?? "");
      setError(null);
    } catch { if (mounted.current && revision.current === ticket) setError("box_guide_load_failed"); }
    finally { if (mounted.current && revision.current === ticket) setLoading(false); }
  }, []);

  useEffect(() => {
    mounted.current = true;
    const releasePort = retainGuidePort();
    void refresh();
    return () => {
      mounted.current = false;
      runRevision.current += 1;
      revision.current += 1;
      active.current?.abort();
      releasePort();
    };
    // One mounted guide owns its frozen run and the USB connection.
  }, [refresh]);

  const connect = useCallback(async (signal: AbortSignal) => {
    signal.throwIfAborted();
    const store = useLuminaBoxGuidedSerialStore;
    if (store.getState().status === "disconnected") store.getState().connectPanel();
    const deadline = Date.now() + 45_000;
    while (Date.now() < deadline) {
      if (store.getState().status === "connected") return;
      if (store.getState().status === "disconnected") throw new Error("box_guide_disconnected");
      await boxGuideDelay(100, signal);
    }
    throw new Error("box_guide_usb_timeout");
  }, []);

  const execute = useCallback(async (
    run: GuideSession, retry?: CaptureIssue | BoxProfileRetry,
  ) => {
    if (!mounted.current || working.current) return;
    working.current = true;
    const controller = new AbortController();
    active.current = controller;
    setBusy(true); setError(null); setSampleCount(0);
    if (!retry) setReflectanceIssue(null);
    setSession(run);
    const confirmedCapture = retry && "capture" in retry ? retry : undefined;
    let failureKey = "box_guide_load_failed";
    let attemptedCapture: Omit<CaptureIssue, "warning"> | undefined;
    try {
      updatePhase("connecting");
      const needsPicker = run.index < run.steps.length;
      if (needsPicker && !confirmedCapture && useLuminaBoxGuidedSerialStore.getState().status === "disconnected") {
        useLuminaBoxGuidedSerialStore.getState().connectPanel();
      }
      const all = (await listBackedGradientDatasets()) as LuminaBoxMaterialDataset[];
      controller.signal.throwIfAborted();
      if (!run.steps.every((step) => all.some((item) => isBoxGuideStepCurrent(step, item)))) throw new Error("box_guide_invalid_target");
      const revisions = new Map(all.map(item => [item.dataset_id, item.revision]));
      if (confirmedCapture && (confirmedCapture.datasetId !== run.steps[run.index]?.datasetId
        || confirmedCapture.revision !== revisions.get(confirmedCapture.datasetId))) throw new Error("box_guide_invalid_target");
      const reader = new BoxGuideReader(useLuminaBoxGuidedSerialStore);
      failureKey = "box_guide_usb_timeout";
      let current = run;
      const persist = async (step: BoxGuideStep, request: BackedGradientCaptureRequest) => {
        updatePhase("saving");
        failureKey = "box_guide_save_failed";
        attemptedCapture = { capture: request, datasetId: step.datasetId, revision: revisions.get(step.datasetId)! };
        const saved = await saveBackedGradientCapture(step.datasetId, request);
        controller.signal.throwIfAborted();
        attemptedCapture = undefined;
        revisions.set(step.datasetId, saved.dataset.revision);
        setReflectanceIssue(null);
        setDatasets(previous => previous.map(item => item.dataset_id === saved.dataset.dataset_id ? saved.dataset as LuminaBoxMaterialDataset : item));
        const measurement = request.measurement;
        current = { ...current, index: current.index + 1, lastCard: boxGuideCardKey(step),
          lastReflection: measurement && measurement.mode !== "transmit" ? measurement.reflectance_xyz : undefined };
        setSession(current);
        updatePhase("saved");
        await boxGuideDelay(400, controller.signal);
        failureKey = "box_guide_usb_timeout";
      };
      if (confirmedCapture) await persist(current.steps[current.index], { ...confirmedCapture.capture, allow_anomalous_reference: true });
      if (current.index < current.steps.length) {
        await connect(controller.signal);
        await exclusive(controller.signal, () => reader.startLive(controller.signal));
      }
      const connectedAt = useLuminaBoxGuidedSerialStore.getState().trace.filter((item) => item.event === "connect_started").at(-1)?.at ?? Date.now();
      while (current.index < current.steps.length) {
        const step = current.steps[current.index];
        if (mounted.current) setDisplayedStep(step);
        const sameCard = current.lastCard === boxGuideCardKey(step);
        if (current.lastCard != null) {
          updatePhase("warming");
          await exclusive(controller.signal, () => reader.startLive(controller.signal));
        }
        setSampleCount(0);
        let measurement: LuminaBoxMeasurement | null = null;
        const warmup = connectedAt + 6500 - Date.now();
        if (warmup > 0) { updatePhase("warming"); await boxGuideDelay(warmup, controller.signal); }
        for (let attempt = 0; attempt < 3; attempt++) {
          const initialConfirmation = confirmation.current;
          manualRequestedRef.current = false;
          setManualRequested(false);
          accepting.current = true; setAcceptingConfirmation(true);
          updatePhase(sameCard ? "moving" : "placing");
          measurement = await measureAlignedPatch(controller.signal, {
            reference: current.lastReflection, initialConfirmation, confirmed: () => confirmation.current,
            automatic: () => mode.current === "auto" && (current.index === 0 || !!current.lastReflection),
            report: (next, count) => { updatePhase(next); setSampleCount(count); },
            measure: () => {
              accepting.current = false; setAcceptingConfirmation(false);
              return exclusive(controller.signal, () => reader.measure(step.patchIndex, controller.signal));
            },
          });
          if (measurement) break;
          updatePhase("warming");
          await exclusive(controller.signal, () => reader.startLive(controller.signal));
        }
        if (!measurement) throw new Error("box_guide_unstable");
        if (controller.signal.aborted) throw new DOMException("Aborted", "AbortError");
        const routed = routeBackedGradientMeasurement(step.target, current.captureId, measurement, new Date().toISOString(), {
          sampleName: step.target.sample_role === "bare_backing" ? "3 mm reference" : `${step.thickness.toFixed(2)} mm`, notes: "",
        });
        if (routed.result !== "ready" || Math.abs(routed.request.overlay_mm - step.thickness) > 0.00001) throw new Error("box_guide_invalid_target");
        await persist(step, routed.request);
      }
      let result: GuideOutcome = "readings";
      const targetIds = current.datasetIds?.length
        ? current.datasetIds
        : [...new Set(current.steps.map(step => step.datasetId))];
      if (generateRef.current || run.index >= run.steps.length) {
        failureKey = "box_guide_fit_failed";
        updatePhase("generating");
        result = await finishGuideProfiles(targetIds, controller.signal, retry && "operation" in retry ? retry : undefined,
          () => window.confirm(t("lumina_box_material_update_confirm")));
      }
      if (controller.signal.aborted) throw new DOMException("Aborted", "AbortError");
      setReflectanceIssue(null);
      setCompletedIds(targetIds);
      setOutcome(result);
      setSession(null);
      updatePhase("done");
    } catch (cause) {
      if (mounted.current) setReflectanceIssue(null);
      if (!sessionRef.current && controller.signal.aborted) updatePhase("idle");
      else if (controller.signal.aborted) updatePhase("paused");
      else {
        const warning = getBoxReflectanceWarning(cause);
        if (mounted.current) {
          if (cause instanceof BoxProfileWarning) {
            setReflectanceIssue(cause);
          } else if (warning && attemptedCapture) {
            setReflectanceIssue({ warning, ...attemptedCapture });
          } else {
            setError(cause instanceof Error && cause.message.startsWith("box_guide_") ? cause.message : failureKey);
          }
        }
        updatePhase("error");
      }
    } finally {
      accepting.current = false;
      working.current = false;
      if (active.current === controller) active.current = null;
      if (mounted.current) { setBusy(false); setManualRequested(false); setAcceptingConfirmation(false); }
    }
  }, [connect, exclusive, setSession, t, updatePhase]);

  const startDataset = useCallback((dataset: LuminaBoxMaterialDataset, remeasure = false, partner?: LuminaBoxMaterialDataset) => {
    if (!mounted.current || working.current || sessionRef.current) return;
    const members = partner ? [dataset, partner] : [dataset];
    const steps = buildBoxGuideSteps(members, remeasure);
    runRevision.current += 1;
    ++revision.current;
    setLoading(false);
    setDatasetId(dataset.dataset_id);
    setDatasets(previous => [...new Map([...previous, ...members].map(item => [item.dataset_id, item])).values()]);
    setDisplayedStep(undefined);
    setOutcome("readings");
    if (!steps.length) { setPhase("done"); return; }
    const run: GuideSession = { captureId: createRandomUuid(), steps, datasetIds: members.map(item => item.dataset_id), index: 0 };
    setMonitorEnabled(true);
    void execute(run);
  }, [execute]);

  const generateDataset = useCallback((dataset: LuminaBoxMaterialDataset) => {
    if (!mounted.current || working.current || sessionRef.current) return;
    if (buildBoxGuideSteps([dataset], false).length > 0) return;
    runRevision.current += 1;
    ++revision.current;
    setLoading(false);
    setDatasetId(dataset.dataset_id);
    setDatasets(previous => [...new Map([...previous, dataset].map(item => [item.dataset_id, item])).values()]);
    setDisplayedStep(undefined);
    setOutcome("readings");
    const run: GuideSession = { captureId: createRandomUuid(), steps: [], datasetIds: [dataset.dataset_id], index: 0 };
    void execute(run);
  }, [execute]);

  const startCreatedDataset = useCallback(async (create: () => Promise<{
    dataset: LuminaBoxMaterialDataset; partner?: LuminaBoxMaterialDataset;
  } | null>) => {
    if (!mounted.current) return;
    const ticket = ++runRevision.current;
    const result = await create();
    if (result && mounted.current && ticket === runRevision.current) startDataset(result.dataset, false, result.partner);
  }, [startDataset]);

  const pause = useCallback(() => active.current?.abort(), []);
  const resume = useCallback(() => {
    if (!sessionRef.current) return;
    setMonitorEnabled(true);
    const archive = reflectanceIssue instanceof BoxProfileWarning && reflectanceIssue.operation.stage === "archive"
      ? { operation: reflectanceIssue.operation, confirmedTokens: null } : undefined;
    void execute(sessionRef.current, archive);
  }, [execute, reflectanceIssue]);
  const canConfirmReflectance = !!reflectanceIssue && ("capture" in reflectanceIssue || !!reflectanceIssue.confirmedTokens);
  const confirmReflectance = useCallback(() => {
    if (canConfirmReflectance && reflectanceIssue && sessionRef.current === session && session) void execute(session, reflectanceIssue);
  }, [canConfirmReflectance, execute, reflectanceIssue, session]);
  const reset = useCallback(() => {
    if (working.current) return;
    runRevision.current += 1;
    setSession(null);
    if (mounted.current) { setDisplayedStep(undefined); setPhase("idle"); setError(null); setReflectanceIssue(null); }
  }, [setSession]);

  const deleteDataset = useCallback(async (targetId: string) => {
    if (working.current || sessionRef.current) return false;
    try {
      await deleteBackedGradientDataset(targetId);
      if (!mounted.current) return false;
      setDatasets((previous) => {
        const next = previous.filter((item) => item.dataset_id !== targetId);
        setDatasetId((current) => (current === targetId ? next[0]?.dataset_id ?? "" : current));
        return next;
      });
      setCompletedIds((previous) => previous.filter((id) => id !== targetId));
      setError(null);
      return true;
    } catch {
      if (mounted.current) setError("box_setup_delete_failed");
      return false;
    }
  }, []);

  const resumeLive = useCallback(() => {
    setError(null);
    setMonitorEnabled(true);
    setMonitorAttempt((value) => value + 1);
  }, []);

  const confirmPosition = useCallback(() => {
    if (working.current && accepting.current && !manualRequestedRef.current) {
      manualRequestedRef.current = true;
      confirmation.current++;
      setManualRequested(true);
    }
  }, []);

  const dataset = useMemo(
    () => datasets.find((item) => item.dataset_id === datasetId),
    [datasets, datasetId],
  );
  const step = useMemo(
    () => session?.steps[Math.min(session.index, session.steps.length - 1)] ?? displayedStep
      ?? (dataset ? buildBoxGuideSteps([dataset], true)[0] : undefined),
    [displayedStep, session, dataset],
  );
  const serial = useMemo(() => ({ status: serialStatus }), [serialStatus]);

  return {
    serial, datasets, dataset, loading, session, phase, busy, error,
    reflectanceWarning: reflectanceIssue?.warning ?? null, outcome, completedIds,
    sampleCount, usbBusy, setMonitorEnabled, captureMode, setCaptureMode, manualRequested, acceptingConfirmation,
    resumeLive, confirmPosition, confirmReflectance,
    canConfirmReflectance,
    reflectanceStage: reflectanceIssue instanceof BoxProfileWarning ? reflectanceIssue.operation.stage : "capture" as const,
    generate, setGenerate, step,
    startDataset, generateDataset, startCreatedDataset, deleteDataset, pause, resume, reset,
  };
}
