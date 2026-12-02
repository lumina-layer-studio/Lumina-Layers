import { Component, memo, Suspense, useCallback, useMemo, useRef, useState, useEffect, type ComponentRef, type ReactNode } from "react";
import { useThree } from "@react-three/fiber";
import { OrbitControls } from "@react-three/drei";
import { MathUtils } from "three";
import { ArrowPathIcon } from "@heroicons/react/24/outline";
import type { BoxGuideStep } from "../api/luminaBoxGuidePlan";
import type { BoxGuidePhase } from "../hooks/useLuminaBoxGuided";
import type { BoxKey } from "../api/luminaBoxPanel";
import { useBoxDisplayVisible } from "../hooks/useBoxDisplayVisible";
import LuminaBoxVirtualFace, { type VirtualBoxControls } from "./LuminaBoxVirtualFace";
import GuideModel from "./LuminaBoxGuideModel";
import { clearGuideModel, restartPendingGuideModel } from "./luminaBoxModelAsset";
import BoxCanvas from "./LuminaBoxCanvas";
import { useI18n } from "../i18n/context";
import { wellClass } from "./ui/panelPrimitives";

export interface SceneProps extends VirtualBoxControls {
  fitViewport?: boolean;
  step?: BoxGuideStep;
  phase: BoxGuidePhase;
  sampleCount: number;
  previousPatch: number;
  showCard: boolean;
}

const KEYBOARD: Record<string, BoxKey> = { ArrowUp: "up", ArrowDown: "down", Enter: "ok", Escape: "back" };
const CAMERA_TARGET: [number, number, number] = [0, -1.5, 4];
const CAMERA_DIR_LEN = Math.hypot(20, -62, 128);
const CAMERA_DIR: [number, number, number] = [20 / CAMERA_DIR_LEN, -62 / CAMERA_DIR_LEN, 128 / CAMERA_DIR_LEN];

function GuideCamera({ revision }: { revision: number }) {
  const camera = useThree((state) => state.camera);
  const size = useThree((state) => state.size);
  const invalidate = useThree((state) => state.invalidate);
  const controls = useRef<ComponentRef<typeof OrbitControls>>(null);

  useEffect(() => {
    const aspect = size.width > 0 && size.height > 0 ? size.width / size.height : 1.6;
    const vFovRad = MathUtils.degToRad(38);
    const hFovRad = 2 * Math.atan(Math.tan(vFovRad / 2) * aspect);
    // Keep ~20% margin around the entire 53mm housing + top ↑ button at every aspect ratio.
    const distForHeight = 148;
    const distForWidth = (40 / Math.max(0.18, Math.sin(hFovRad / 2))) * 1.1;
    const distance = Math.max(distForHeight, distForWidth);

    camera.position.set(
      CAMERA_TARGET[0] + CAMERA_DIR[0] * distance,
      CAMERA_TARGET[1] + CAMERA_DIR[1] * distance,
      CAMERA_TARGET[2] + CAMERA_DIR[2] * distance,
    );
    controls.current?.target.set(CAMERA_TARGET[0], CAMERA_TARGET[1], CAMERA_TARGET[2]);
    controls.current?.update();
    invalidate();
  }, [camera, size.width, size.height, revision, invalidate]);

  return (
    <OrbitControls
      ref={controls}
      target={CAMERA_TARGET}
      enablePan={false}
      enableDamping={false}
      minDistance={45}
      maxDistance={320}
      minPolarAngle={0.08}
      maxPolarAngle={Math.PI * 0.46}
      onChange={() => invalidate()}
    />
  );
}

class SceneBoundary extends Component<{ children: ReactNode; fallback: ReactNode; onFailed(): void }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidCatch() { this.props.onFailed(); }
  render() { return this.state.failed ? this.props.fallback : this.props.children; }
}

const LuminaBoxGuideScene = memo(function LuminaBoxGuideScene(props: SceneProps) {
  const { t } = useI18n();
  const [viewRevision, setViewRevision] = useState(0);
  const keyPressRef = useRef<((key: BoxKey) => void) | null>(null);
  const host = useRef<HTMLDivElement>(null);
  const visible = useBoxDisplayVisible(host);
  const [failure, setFailure] = useState<"context" | "model" | null>(null);
  const [attempt, setAttempt] = useState(0);
  const contextFailed = useCallback(() => setFailure("context"), []);
  const modelFailed = useCallback(() => setFailure("model"), []);
  const resetView = () => {
    if (failure === "model") clearGuideModel();
    else if (!failure) restartPendingGuideModel();
    if (failure) { setFailure(null); setAttempt(value => value + 1); }
    setViewRevision(value => value + 1);
  };

  const badgeText = useMemo(() => {
    if (!props.showCard || !props.step) return null;
    if (props.step.target.sample_role === "bare_backing") return t("box_guide_bare");
    const backing = t(props.step.target.backing === "W" ? "lumina_box_material_white_backing" : "lumina_box_material_black_backing");
    return `${backing} · #${props.step.patchIndex + 1} · ${props.step.thickness.toFixed(2)} mm`;
  }, [props.showCard, props.step, t]);

  const keyLabels = useMemo<Record<BoxKey, string>>(() => ({
    up: t("box_remote_up"),
    ok: t("box_remote_ok"),
    down: t("box_remote_down"),
    back: t("box_remote_back"),
  }), [t]);

  const fallback = (
    <div className="box-virtual-fallback">
      <p className="text-xs text-slate-500 dark:text-slate-400">{t("box_guide_scene_fallback")}</p>
      <LuminaBoxVirtualFace
        visible={visible}
        store={props.store}
        enabled={props.enabled}
        labels={keyLabels}
        onPress={props.onPress}
      />
    </div>
  );

  return (
    <div
      className={`${wellClass} relative isolate flex min-h-[200px] w-full flex-1 flex-col overflow-hidden bg-gradient-to-b from-slate-100/90 to-slate-200/70 outline-none focus-visible:ring-4 focus-visible:ring-[var(--focus-ring)] dark:from-slate-900/90 dark:to-slate-950/90 ${props.fitViewport ? "[@media(min-width:1024px)_and_(min-height:700px)_and_(max-height:760px)]:min-h-0" : ""}`}
      ref={host}
      role="group"
      tabIndex={0}
      aria-label={t("box_guide_scene_label")}
      data-testid="lumina-box-guide-scene"
      onPointerDown={(event) => {
        if (!(event.target as HTMLElement).closest("button")) event.currentTarget.focus();
      }}
      onKeyDown={(event) => {
        if ((event.target as HTMLElement).closest("button")) return;
        const key = KEYBOARD[event.key];
        if (!key || event.altKey || event.ctrlKey || event.metaKey) return;
        event.preventDefault();
        event.stopPropagation();
        if (!event.repeat && props.enabled) {
          if (props.onPress(key)) keyPressRef.current?.(key);
        }
      }}
    >
      {/* Top HUD overlay */}
      <div className="pointer-events-none absolute inset-x-3 top-3 z-10 flex items-start justify-between gap-2">
        <div className="flex flex-col gap-1">
          <div className="inline-flex w-fit items-center gap-2 rounded-lg bg-[var(--surface-panel-strong)]/90 px-2.5 py-1 text-xs font-medium text-slate-700 backdrop-blur-sm dark:text-slate-200">
            <span>{t("box_virtual_original_model")}</span>
            {badgeText && (
              <>
                <span className="h-3 w-px bg-slate-300 dark:bg-slate-600" />
                <span className="font-semibold tabular-nums text-blue-600 dark:text-blue-400">{badgeText}</span>
              </>
            )}
          </div>
          <span className="px-1 text-[11px] text-slate-500 dark:text-slate-400">
            {t(props.showCard ? "box_live_position_guide" : "box_virtual_controls_hint")}
          </span>
        </div>

        <button
          type="button"
          onClick={resetView}
          className="pointer-events-auto inline-flex min-h-8 items-center gap-1.5 rounded-lg bg-[var(--surface-panel-strong)]/90 px-2.5 py-1 text-xs font-medium text-slate-600 backdrop-blur-sm transition-colors hover:bg-[var(--surface-panel-strong)] hover:text-slate-900 focus-visible:outline-none focus-visible:ring-4 focus-visible:ring-[var(--focus-ring)] dark:text-slate-300 dark:hover:text-white"
        >
          <ArrowPathIcon className="h-3.5 w-3.5" />
          <span>{t("box_virtual_reset_view")}</span>
        </button>
      </div>

      {/* Bottom example disclaimer */}
      {props.showCard && props.step?.target.material_symbol === "material" && (
        <div className="pointer-events-none absolute bottom-3 left-3 z-10 rounded-md bg-[var(--surface-panel-strong)]/80 px-2 py-0.5 text-[11px] text-slate-500 backdrop-blur-sm dark:text-slate-400">
          {t("box_guide_example_orange")}
        </div>
      )}

      <div className="min-h-0 flex-1 w-full">
        {failure ? fallback : <BoxCanvas key={attempt} onFailed={contextFailed}>
          <SceneBoundary fallback={null} onFailed={modelFailed}>
            <ambientLight intensity={1.35} />
            <directionalLight position={[45, -80, 110]} intensity={2.3} />
            <directionalLight position={[-80, 40, 70]} intensity={0.85} />
            <Suspense fallback={null}>
              <GuideModel onFailed={modelFailed} {...props} visible={visible} keyPressRef={keyPressRef} labels={keyLabels} />
            </Suspense>
            <GuideCamera revision={viewRevision} />
          </SceneBoundary>
        </BoxCanvas>}
      </div>
    </div>
  );
});

export default LuminaBoxGuideScene;
