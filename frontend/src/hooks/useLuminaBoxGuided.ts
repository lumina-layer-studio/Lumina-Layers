import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createRandomUuid } from "../utils/randomId";
import { listBackedGradientDatasets } from "../api/luminaBoxBackedGradient";
import { BoxGuideReader, boxGuideDelay } from "../api/luminaBoxGuided";
import { boxGuideCardKey, buildBoxGuideSteps, isBoxGuideStepCurrent, type BoxGuideStep } from "../api/luminaBoxGuidePlan";
import { reconcileCapture, restoreGuideCheckpoint, type CaptureConflict, type ConflictChoice, type GuideSession, type PendingCapture } from "../api/luminaBoxGuidePersistence";
import { useLuminaBoxGuideCheckpoint } from "./useLuminaBoxGuideCheckpoint";
import { finishGuideProfiles, type GuideOutcome } from "../api/luminaBoxGuideFit";
import { measureAlignedPatch } from "../api/luminaBoxGuideSampling";
import type { LuminaBoxMaterialDataset } from "../api/luminaBoxMaterials";
import type { LuminaBoxMeasurement } from "../api/luminaBoxSerial";
import { useLuminaBoxGuidedSerialStore } from "../stores/luminaBoxGuidedSerialStore";
import { backedGradientSlotKey, routeBackedGradientMeasurement } from "../utils/luminaBoxBackedGradientCapture";
import type { BoxXYZ } from "../api/luminaBoxMotion";

export type BoxGuidePhase = "idle" | "connecting" | "placing" | "moving" | "sampling" | "saving"
  | "saved" | "generating" | "warming" | "confirm" | "manual" | "conflict" | "paused" | "done" | "error";

export function useLuminaBoxGuided() {
  const serialStatus = useLuminaBoxGuidedSerialStore(state => state.status);
  const boot = useLuminaBoxGuidedSerialStore(state => state.panelFrame?.boot ?? null);
  const [completedIds, setCompletedIds] = useState<string[]>([]);
  const [outcome, setOutcome] = useState<GuideOutcome>("readings");
  const [datasets, setDatasets] = useState<LuminaBoxMaterialDataset[]>([]);
  const [datasetId, setDatasetId] = useState("");
  const [phase, setPhase] = useState<BoxGuidePhase>("idle");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sampleCount, setSampleCount] = useState(0);
  const [displayedStep, setDisplayedStep] = useState<BoxGuideStep | undefined>();
  const [usbBusy, setUsbBusy] = useState(false);
  const [monitorEnabled, setMonitorEnabled] = useState(true);
  const [monitorAttempt, setMonitorAttempt] = useState(0);
  const [conflict, setConflict] = useState<CaptureConflict | null>(null);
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
  const onOwnershipLost = useCallback(() => {
    setConflict(null);
    setDisplayedStep(undefined);
    active.current?.abort();
  }, []);
  const onRestore = useCallback((run: GuideSession | null) => {
    if (run) { setDatasetId(run.steps[0].datasetId); setPhase("paused"); }
  }, []);
  const { status: checkpointStatus, retryRestore, session, checkpoint, remember, mode, captureMode, setCaptureMode, generateRef, generate, setGenerate }
    = useLuminaBoxGuideCheckpoint(working, onRestore, onOwnershipLost, setError);
  const hydrated = checkpointStatus === "ready";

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
    if (!hydrated || busy || !monitorEnabled || serialStatus !== "connected" || !boot) return;
    const controller = new AbortController();
    void exclusive(controller.signal, () => new BoxGuideReader(useLuminaBoxGuidedSerialStore).startLive(controller.signal))
      .catch((cause) => {
        if (!controller.signal.aborted && mounted.current) setError(cause instanceof Error ? cause.message : "box_guide_usb_timeout");
      });
    return () => controller.abort();
    // USB setup runs once per connection or explicit return from manual control.
  }, [hydrated, boot, serialStatus, busy, monitorEnabled, monitorAttempt, exclusive]);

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
    void refresh();
    return () => {
      mounted.current = false;
      runRevision.current += 1;
      revision.current += 1;
      active.current?.abort();
      void useLuminaBoxGuidedSerialStore.getState().disconnect();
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

  const commitPending = useCallback(async (signal: AbortSignal, selections: Map<string, Record<string, string>>, choice?: ConflictChoice) => {
    if (!checkpoint.current.pending || !checkpoint.current.session) return true;
    const result = await reconcileCapture(checkpoint.current.session, checkpoint.current.pending, signal, choice);
    signal.throwIfAborted();
    selections.set(result.dataset.dataset_id, result.dataset.selected_capture_ids);
    setDatasets(previous => previous.map(item => item.dataset_id === result.dataset.dataset_id ? result.dataset : item));
    setConflict(result.conflict);
    if (result.conflict) { updatePhase("conflict"); return false; }
    await remember(result.session, null, signal);
    return true;
  }, [checkpoint, remember, updatePhase]);

  const execute = useCallback(async (run: GuideSession, choice?: ConflictChoice) => {
    if (!mounted.current || !hydrated || working.current) return;
    working.current = true;
    const controller = new AbortController();
    active.current = controller;
    setBusy(true); setError(null); setSampleCount(0);
    let failureKey = "box_guide_load_failed";
    try {
      updatePhase("connecting");
      const needsPicker = !checkpoint.current.pending && run.index < run.steps.length;
      if (!checkpoint.current.session) {
        const stored = await restoreGuideCheckpoint(controller.signal);
        if (!stored.ownerCaptureId) checkpoint.current = stored;
      }
      await remember(run, checkpoint.current.pending, controller.signal);
      controller.signal.throwIfAborted();
      if (needsPicker && useLuminaBoxGuidedSerialStore.getState().status === "disconnected") {
        useLuminaBoxGuidedSerialStore.getState().connectPanel();
      }
      const all = (await listBackedGradientDatasets()) as LuminaBoxMaterialDataset[];
      controller.signal.throwIfAborted();
      if (!run.steps.every((step) => all.some((item) => isBoxGuideStepCurrent(step, item)))) throw new Error("box_guide_invalid_target");
      const selections = new Map(all.map(item => [item.dataset_id, item.selected_capture_ids]));
      if (checkpoint.current.pending) {
        failureKey = "box_guide_save_failed";
        if (!await commitPending(controller.signal, selections, choice)) return;
      }
      const reader = new BoxGuideReader(useLuminaBoxGuidedSerialStore);
      failureKey = "box_guide_usb_timeout";
      if (checkpoint.current.session && checkpoint.current.session.index < run.steps.length) {
        await connect(controller.signal);
        await exclusive(controller.signal, () => reader.startLive(controller.signal));
      }
      const connectedAt = useLuminaBoxGuidedSerialStore.getState().trace.filter((item) => item.event === "connect_started").at(-1)?.at ?? Date.now();
      let previousCard: string | null = checkpoint.current.session?.lastCard ?? null;
      let reference: BoxXYZ | undefined = checkpoint.current.session?.lastReflection;
      while (checkpoint.current.session && checkpoint.current.session.index < run.steps.length) {
        const current = checkpoint.current.session;
        const step = current.steps[current.index];
        if (mounted.current) setDisplayedStep(step);
        const sameCard = previousCard === boxGuideCardKey(step);
        if (previousCard !== null) {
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
            reference, initialConfirmation, confirmed: () => confirmation.current,
            automatic: () => mode.current === "auto" && (current.index === 0 || !!reference),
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
        const routed = routeBackedGradientMeasurement(step.target, run.captureId, measurement, new Date().toISOString(), {
          sampleName: step.target.sample_role === "bare_backing" ? "3 mm reference" : `${step.thickness.toFixed(2)} mm`, notes: "",
        });
        if (routed.result !== "ready" || Math.abs(routed.request.overlay_mm - step.thickness) > 0.00001) throw new Error("box_guide_invalid_target");
        const slot = backedGradientSlotKey(step.target, step.thickness);
        const expectedSelectedRecordId = selections.get(step.datasetId)?.[slot] ?? null;
        const frozen: PendingCapture = { datasetId: step.datasetId, request: routed.request, expectedSelectedRecordId };
        await remember(current, frozen, controller.signal);
        updatePhase("saving");
        failureKey = "box_guide_save_failed";
        if (!await commitPending(controller.signal, selections)) return;
        previousCard = boxGuideCardKey(step);
        reference = measurement.mode === "transmit" ? undefined : measurement.reflectance_xyz;
        if (controller.signal.aborted) throw new DOMException("Aborted", "AbortError");
        updatePhase("saved");
        await boxGuideDelay(400, controller.signal);
        failureKey = "box_guide_usb_timeout";
      }
      let result: GuideOutcome = "readings";
      if (generateRef.current && !run.recoveryOnly) {
        failureKey = "box_guide_fit_failed";
        updatePhase("generating");
        result = await finishGuideProfiles([...new Set(run.steps.map(step => step.datasetId))], controller.signal);
      }
      if (controller.signal.aborted) throw new DOMException("Aborted", "AbortError");
      setCompletedIds(run.datasetIds ?? [...new Set(run.steps.map(item => item.datasetId))]);
      setOutcome(result);
      await remember(null, null, controller.signal);
      updatePhase("done");
    } catch (cause) {
      if (!checkpoint.current.session && controller.signal.aborted) updatePhase("idle");
      else if (controller.signal.aborted) updatePhase("paused");
      else {
        const key = cause instanceof Error && cause.message.startsWith("box_guide_") ? cause.message : failureKey;
        if (mounted.current) setError(key);
        updatePhase("error");
      }
    } finally {
      accepting.current = false;
      working.current = false;
      if (active.current === controller) active.current = null;
      if (mounted.current) { setBusy(false); setManualRequested(false); setAcceptingConfirmation(false); }
    }
  }, [checkpoint, commitPending, connect, exclusive, generateRef, hydrated, mode, remember, updatePhase]);

  const startDataset = useCallback((dataset: LuminaBoxMaterialDataset, remeasure = false, partner?: LuminaBoxMaterialDataset) => {
    if (!hydrated || !mounted.current || working.current || checkpoint.current.session || checkpoint.current.pending) return;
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
    const run = { captureId: createRandomUuid(), steps, datasetIds: members.map(item => item.dataset_id), index: 0 };
    setMonitorEnabled(true); void execute(run);
  }, [checkpoint, execute, hydrated]);

  const startCreatedDataset = useCallback(async (create: () => Promise<{
    dataset: LuminaBoxMaterialDataset; partner?: LuminaBoxMaterialDataset;
  } | null>) => {
    if (!hydrated || !mounted.current) return;
    const ticket = ++runRevision.current;
    const result = await create();
    if (result && mounted.current && ticket === runRevision.current) startDataset(result.dataset, false, result.partner);
  }, [hydrated, startDataset]);

  const pause = useCallback(() => active.current?.abort(), []);
  const resume = useCallback(() => { if (checkpoint.current.session) { setMonitorEnabled(true); void execute(checkpoint.current.session); } }, [checkpoint, execute]);
  const resolveConflict = useCallback((choice: ConflictChoice) => {
    if (checkpoint.current.session && checkpoint.current.pending) void execute(checkpoint.current.session, choice);
  }, [checkpoint, execute]);
  const reset = useCallback(() => {
    if (!hydrated || working.current) return;
    runRevision.current += 1;
    void remember(null).then(() => {
      if (mounted.current) { setConflict(null); setDisplayedStep(undefined); setPhase("idle"); setError(null); }
    }).catch(cause => {
      if (mounted.current) { setPhase("idle"); setError(cause.message); }
    });
  }, [hydrated, remember]);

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
    serial, datasets, dataset, loading, checkpointStatus, retryRestore, session, phase, busy, error, outcome, completedIds,
    sampleCount, usbBusy, setMonitorEnabled, captureMode, setCaptureMode, manualRequested, acceptingConfirmation,
    resumeLive, confirmPosition, generate, setGenerate, step, hasPending: !!checkpoint.current.pending,
    startDataset, startCreatedDataset, pause, resume, reset, conflict, resolveConflict,
  };
}
