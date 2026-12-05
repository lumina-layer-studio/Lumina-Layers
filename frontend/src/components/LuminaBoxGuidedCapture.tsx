import { lazy, Suspense, useCallback, useEffect, useMemo, useRef } from "react";
import GuideCaptureTask from "./LuminaBoxGuideCaptureTask";
import { useI18n } from "../i18n/context";
import { useLuminaBoxGuided } from "../hooks/useLuminaBoxGuided";
import { useLuminaBoxPanelController } from "../hooks/useLuminaBoxPanelController";
import { useLuminaBoxGuidedSerialStore } from "../stores/luminaBoxGuidedSerialStore";
import { useLuminaBoxDeviceConnection, type BoxConnectionState } from "../hooks/useLuminaBoxDeviceConnection";
import { useLuminaBoxMaterialSetup } from "../hooks/useLuminaBoxMaterialSetup";
import LuminaBoxLiveReadout from "./LuminaBoxLiveReadout";
import { BACKED_GRADIENT_THICKNESSES } from "../api/luminaBoxBackedGradient";
import { backedGradientSlotKey } from "../utils/luminaBoxBackedGradientCapture";
import { boxGuideCardKey } from "../api/luminaBoxGuidePlan";
import DualCardProgress from "./LuminaBoxGuideProgress";
import GuideHistory from "./LuminaBoxGuideHistory";
import { captureTracks, previewTracks, xyzPercentToSrgb } from "../utils/luminaBoxGuideProgress";
import type { BoxRemote } from "./LuminaBoxDevicePanel";
import type { BoxKey } from "../api/luminaBoxPanel";
import { cardClass, wellClass } from "./ui/panelPrimitives";

const GuideScene = lazy(() => import("./LuminaBoxGuideScene"));

const CONNECTION_HINTS: Partial<Record<BoxConnectionState, string>> = {
  authorize: "box_setup_authorize_hint",
  multiple: "box_setup_choose_hint",
  paused: "box_setup_paused_hint",
  failed: "box_setup_connection_failed",
  unsupported: "box_device_unsupported",
};

export interface GuidedTopBarBridge {
  state: BoxConnectionState;
  fresh: boolean;
  cal: number | null;
  busy: boolean;
  autoEnabled: boolean;
  choose: () => void;
  pause: () => void;
  resume: () => void;
  toggleAuto: () => void;
  remote: BoxRemote;
}

export default function LuminaBoxGuidedCapture({
  fitViewport = false,
  onBridgeChange,
}: {
  fitViewport?: boolean;
  onBridgeChange?: (bridge: GuidedTopBarBridge) => void;
}) {
  const { t } = useI18n();
  const guide = useLuminaBoxGuided();
  const device = useLuminaBoxDeviceConnection(guide.busy || guide.usbBusy);
  const setup = useLuminaBoxMaterialSetup();
  const remote = useLuminaBoxPanelController(
    useLuminaBoxGuidedSerialStore,
    true,
    guide.usbBusy,
    guide.busy || guide.usbBusy,
  );

  const { step, session, phase, setMonitorEnabled, resumeLive } = guide;
  const calValue = remote.hasFrame ? remote.cal : null;
  const whiteCalReady = calValue !== null && (calValue & 1) !== 0;
  const blackCalReady = calValue !== null && (calValue & 2) !== 0;
  const calibrated = whiteCalReady && blackCalReady;
  const hasFrame = remote.fresh && remote.hasFrame;
  const ready = remote.fresh && calibrated;
  const supported = hasFrame && remote.liveSupported;
  const blockedReason = !remote.fresh
    ? CONNECTION_HINTS[device.state] ?? "box_setup_wait_device"
    : !calibrated
      ? !whiteCalReady && !blackCalReady
        ? "box_setup_calibrate_first"
        : !whiteCalReady
          ? "box_setup_calibrate_white_first"
          : "box_setup_calibrate_black_first"
      : "";
  const autoModeReason = guide.usbBusy
    ? "box_live_mode_disabled_syncing"
    : !hasFrame
      ? "box_live_mode_disabled_disconnected"
      : !supported
        ? "box_live_mode_disabled_firmware"
        : "";

  const prevPhaseRef = useRef(phase);
  const rememberBackings = setup?.rememberBackings;
  const refreshBackings = setup?.refresh;
  useEffect(() => {
    const previous = prevPhaseRef.current;
    prevPhaseRef.current = phase;
    if (previous !== "done" && phase === "done") {
      const flow = guide.dataset?.workflow;
      if (flow?.kind === "backing_material") {
        const whiteId = flow.material_symbol === "W" ? flow.backing_material_id : flow.opposite_material_id;
        const blackId = flow.material_symbol === "K" ? flow.backing_material_id : flow.opposite_material_id;
        rememberBackings?.(whiteId, blackId);
        void refreshBackings?.();
      }
    }
  }, [phase, guide.dataset, rememberBackings, refreshBackings]);

  const { state, enabled: autoEnabled, choose, pause: pauseDevice, resume: resumeDevice } = device;
  const toggleAuto = useCallback(() => {
    if (autoEnabled) pauseDevice(); else resumeDevice();
  }, [autoEnabled, pauseDevice, resumeDevice]);
  const remotePress = remote.press;
  const handleScenePress = useCallback((key: BoxKey) => {
    const accepted = remotePress(key);
    if (accepted) setMonitorEnabled(false);
    return accepted;
  }, [setMonitorEnabled, remotePress]);
  const { fresh, controlsReady, notice, stateKey, cal } = remote;
  useEffect(() => {
    onBridgeChange?.({ state, fresh, cal: calValue, busy: guide.busy || guide.usbBusy, autoEnabled,
      choose, pause: pauseDevice, resume: resumeDevice, toggleAuto,
      remote: { fresh, controlsReady, notice, stateKey, cal, press: handleScenePress } });
  }, [state, fresh, controlsReady, notice, stateKey, cal, calValue, guide.busy, guide.usbBusy, autoEnabled,
    choose, pauseDevice, resumeDevice, toggleAuto, handleScenePress, onBridgeChange]);

  const { mode: setupMode, draft } = setup;
  const cardTracks = useMemo(() => captureTracks(guide.datasets, session, step, t, guide.completedIds ?? (guide.dataset ? [guide.dataset.dataset_id] : [])),
    [guide.datasets, session, step, t, guide.completedIds, guide.dataset]);
  const showLiveTracks = (!!session || phase === "done") && cardTracks.length > 0;
  const displayedTracks = showLiveTracks ? cardTracks : previewTracks(setupMode, draft, t);
  const displayedProgressTitle = showLiveTracks ? step?.name ?? guide.dataset?.name ?? ""
    : setupMode === "backings" ? t("box_setup_pair_title") : draft.name.trim() || t("box_setup_title");
  const total = displayedTracks.reduce((sum, item) => sum + item.totalCount, 0);
  const completed = displayedTracks.reduce((sum, item) => sum + item.savedCount, 0);
  const previous = session?.steps[session.index - 1];
  const previousPatch = previous && step && boxGuideCardKey(previous) === boxGuideCardKey(step) ? previous.patchIndex : 0;
  const { patchColors, materialColor } = useMemo(() => {
    const empty = { patchColors: undefined as (string | null)[] | undefined, materialColor: null as string | null };
    if (!step) return empty;
    const activeDataset = guide.datasets.find((item) => item.dataset_id === step.datasetId);
    if (!activeDataset) return empty;
    const capturesById = new Map(activeDataset.captures.map((item) => [item.record_id, item]));
    const colors = BACKED_GRADIENT_THICKNESSES.map((thickness) => {
      const slot = backedGradientSlotKey(step.target, thickness);
      const record = capturesById.get(activeDataset.selected_capture_ids[slot]);
      return record ? xyzPercentToSrgb(record.reflectance_percent_xyz) : null;
    });
    let thickest: { thickness: number; rgb: string } | null = null;
    for (const recordId of Object.values(activeDataset.selected_capture_ids)) {
      const record = capturesById.get(recordId);
      if (!record || record.sample_role !== "coated") continue;
      if (!thickest || record.overlay_mm > thickest.thickness) {
        thickest = { thickness: record.overlay_mm, rgb: xyzPercentToSrgb(record.reflectance_percent_xyz) };
      }
    }
    return { patchColors: colors, materialColor: thickest?.rgb ?? null };
  }, [guide.datasets, step]);
  return (
    <section
      className={`flex min-h-full w-full flex-col gap-3 px-3 text-slate-900 dark:text-slate-100 sm:px-4 lg:px-6 pt-2.5 pb-3 ${fitViewport ? "[@media(min-width:1024px)_and_(min-height:700px)]:h-full [@media(min-width:1024px)_and_(min-height:700px)]:min-h-0 [@media(min-width:1024px)_and_(min-height:700px)]:overflow-hidden" : ""}`}
      data-fit={fitViewport}
      data-tracks={displayedTracks.length}
      data-testid="lumina-box-guided-capture"
    >

      <div className={`grid min-h-0 flex-1 grid-cols-1 gap-3.5 lg:grid-cols-[minmax(0,1fr)_minmax(430px,500px)] xl:grid-cols-[minmax(0,1fr)_minmax(460px,540px)] 2xl:grid-cols-[minmax(0,1fr)_minmax(500px,620px)] min-[2560px]:grid-cols-[minmax(0,1fr)_660px] ${fitViewport ? "[@media(min-width:1024px)_and_(min-height:700px)]:grid-rows-[minmax(0,1fr)]" : ""}`}>

        <div className="flex min-h-0 min-w-0 flex-col gap-3" data-testid="box-guide-left-col">
          <div className={`${cardClass} flex min-h-0 flex-1 flex-col gap-2 p-2.5`}>
            <Suspense
              fallback={
                <div className={`${wellClass} flex min-h-[200px] flex-1 items-center justify-center text-sm text-slate-500 dark:text-slate-400 ${fitViewport ? "[@media(min-width:1024px)_and_(min-height:700px)_and_(max-height:760px)]:min-h-0" : ""}`}>
                  {t("box_guide_scene_loading")}
                </div>
              }
            >
              <GuideScene
                fitViewport={fitViewport}
                step={step}
                phase={phase}
                sampleCount={guide.sampleCount}
                previousPatch={previousPatch}
                store={useLuminaBoxGuidedSerialStore}
                enabled={controlsReady && !guide.busy}
                onPress={handleScenePress}
                showCard={!!session && session.index < session.steps.length}
                patchColors={patchColors}
                materialColor={materialColor}
              />
            </Suspense>

            <div className="shrink-0">
              <LuminaBoxLiveReadout
                calibrated={calibrated}
                supported={supported}
                hasFrame={hasFrame}
                usbBusy={guide.usbBusy}
                busy={guide.busy}
                serialConnected={guide.serial.status === "connected"}
                onResumeLive={resumeLive}
              />
            </div>
          </div>

          <div className="box-progress-scroll shrink-0">
            <DualCardProgress
              datasetName={displayedProgressTitle}
              completed={showLiveTracks ? completed : 0}
              total={total}
              tracks={displayedTracks}
              preview={!showLiveTracks}
            />
          </div>
        </div>

        <div className="flex min-h-0 min-w-0 flex-col gap-3" data-testid="box-guide-right-col">
          <GuideCaptureTask guide={guide} setup={setup} ready={ready} supported={supported}
            blockedReason={blockedReason} autoModeReason={autoModeReason} notice={notice} fitViewport={fitViewport}
            cardTracks={cardTracks} total={total} completed={completed} previousPatch={previousPatch} />
          <GuideHistory
            {...guide}
            fitViewport={fitViewport}
            disabled={guide.busy || !!session || !ready || setup.creating}
            actionsDisabled={guide.busy || !!session || setup.creating}
          />
        </div>
      </div>

    </section>
  );
}
