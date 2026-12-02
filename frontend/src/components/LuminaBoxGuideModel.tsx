import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useFrame, useThree } from "@react-three/fiber";
import { Html, useGLTF } from "@react-three/drei";
import { Color, Group, MathUtils, Mesh, MeshStandardMaterial } from "three";
import { BACKED_GRADIENT_THICKNESSES } from "../api/luminaBoxBackedGradient";
import type { BoxKey } from "../api/luminaBoxPanel";
import type { SceneProps } from "./LuminaBoxGuideScene";
import LuminaBoxVirtualFace from "./LuminaBoxVirtualFace";
import { subscribeGuideModel, releaseGuideModelBytes } from "./luminaBoxModelAsset";
import BoxOledMesh from "./LuminaBoxOledMesh";

const COLORS: Record<string, string> = {
  W: "#f3f0e8",
  K: "#1c1e22",
  R: "#dc5b55",
  Y: "#e8c44d",
  B: "#4186c5",
  C: "#51b9c1",
  M: "#c566a1",
  G: "#69a279",
  material: "#ed6b27",
};

const PATCH_OUTLINE = new Float32Array([-10, -10, 0, 10, -10, 0, 10, 10, 0, -10, 10, 0]);
const HTML_POSITION: [number, number, number] = [0, 0, 18.95];
const HTML_Z_INDEX: [number, number] = [2, 0];
const HTML_STYLE = { pointerEvents: "none" } as const;
// Reusable scratch colors to avoid per-update allocations inside mesh traversal.
const SCRATCH_BASE = new Color();
const SCRATCH_SAMPLE = new Color();
const HOUSING_COLOR = new Color("#454d56");

function prefersReducedMotion(): boolean {
  return typeof window !== "undefined" && typeof window.matchMedia === "function"
    && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

interface GuideModelProps extends SceneProps {
  keyPressRef: React.MutableRefObject<((key: BoxKey) => void) | null>;
  labels: Record<BoxKey, string>;
}

const LoadedGuideModel = memo(function LoadedGuideModel({
  url,
  step,
  phase,
  sampleCount,
  previousPatch,
  showCard,
  store,
  enabled,
  onPress,
  keyPressRef,
  visible,
  labels,
}: GuideModelProps & { url: string }) {
  // Original v0.4 housing meshes and the 7-patch 3MF converted to GLB.
  const { scene } = useGLTF(url);
  useEffect(() => releaseGuideModelBytes(url), [url]);
  const invalidate = useThree((state) => state.invalidate);

  const model = useMemo(() => {
    const housing = scene.clone(true);
    housing.traverse((object) => {
      if (object instanceof Mesh) {
        object.material = Array.isArray(object.material)
          ? object.material.map((material) => material.clone())
          : object.material.clone();
      }
    });
    const card = housing.getObjectByName("gradient_card");
    if (!card) throw new Error("Missing original gradient card geometry");
    card.removeFromParent();
    return { housing, card };
  }, [scene]);

  const strip = useRef<Group>(null);
  const started = useRef(0);
  const patch = Math.max(0, step?.patchIndex ?? 0);
  const bare = step?.target.sample_role === "bare_backing";
  const target = bare ? 86.5 : 26.25 + patch * 20;
  const sampleHex = COLORS[step?.target.material_symbol ?? "W"] ?? COLORS.W;
  const baseHex = COLORS[step?.target.backing ?? "K"] ?? COLORS.K;
  const shouldAnimate = showCard && (phase === "placing" || phase === "moving") && sampleCount < 2 && !prefersReducedMotion();

  useEffect(() => {
    model.housing.traverse((object) => {
      if (!(object instanceof Mesh)) return;
      const cutaway = showCard && (object.name === "reflection_body" || object.name === "display_cover");
      for (const material of Array.isArray(object.material) ? object.material : [object.material]) {
        material.transparent = cutaway;
        material.opacity = cutaway ? 0.22 : 1;
        material.depthWrite = !cutaway;
        if (material instanceof MeshStandardMaterial) {
          material.color.copy(HOUSING_COLOR);
          material.roughness = 0.8;
          material.metalness = 0;
        }
        material.needsUpdate = true;
      }
    });

    SCRATCH_BASE.set(baseHex);
    SCRATCH_SAMPLE.set(sampleHex);
    model.card.traverse((object) => {
      if (!(object instanceof Mesh)) return;
      const material = object.material as MeshStandardMaterial;
      const index = Number(object.name.replace("card_patch_", ""));
      const thickness = BACKED_GRADIENT_THICKNESSES[index] ?? 0.08;
      const coverage = step?.target.material_symbol === "K" ? 1 : 1 - Math.exp(-thickness * 2.5);
      if (bare) {
        material.color.copy(SCRATCH_SAMPLE);
      } else if (object.name === "card_backing") {
        material.color.copy(SCRATCH_BASE);
      } else {
        material.color.copy(SCRATCH_BASE).lerp(SCRATCH_SAMPLE, coverage);
      }
      material.needsUpdate = true;
    });
    invalidate();
  }, [model, showCard, bare, sampleHex, baseHex, step?.target.material_symbol, invalidate]);

  // Geometry and texture maps belong to the cached GLB.
  useEffect(() => () => {
    for (const root of [model.housing, model.card]) {
      root.traverse((object) => {
        if (object instanceof Mesh) {
          for (const material of Array.isArray(object.material) ? object.material : [object.material]) {
            material.dispose();
          }
        }
      });
    }
  }, [model]);

  useEffect(() => {
    started.current = performance.now();
    if (strip.current) {
      strip.current.position.y = phase === "placing"
        ? -35
        : phase === "moving"
          ? 26.25 + previousPatch * 20
          : target;
    }
    invalidate();
  }, [phase, patch, previousPatch, target, invalidate]);

  // Ensure Drei <Html transform> button overlay snaps to settled camera & viewport size
  // under frameloop="demand" without leaving any idle loop running.
  const size = useThree((state) => state.size);
  useEffect(() => {
    if (!visible) return;
    let raf2 = 0;
    const raf1 = window.requestAnimationFrame(() => {
      invalidate();
      raf2 = window.requestAnimationFrame(() => invalidate());
    });
    const timer = window.setTimeout(() => invalidate(), 160);
    return () => {
      window.cancelAnimationFrame(raf1);
      window.cancelAnimationFrame(raf2);
      window.clearTimeout(timer);
    };
  }, [model, size.width, size.height, showCard, visible, invalidate]);

  // On-demand animation driver: ticks ONLY while a strip push guide is active
  // and the page is visible. Completely idle (0 GPU frames/s) otherwise!
  useEffect(() => {
    if (!visible || !shouldAnimate) return;
    let rafId = 0;
    let lastTick = 0;
    const stepLoop = (now: number) => {
      if (typeof document === "undefined" || !document.hidden) {
        if (now - lastTick >= 32) {
          lastTick = now;
          invalidate();
        }
      }
      rafId = window.requestAnimationFrame(stepLoop);
    };
    rafId = window.requestAnimationFrame(stepLoop);
    return () => window.cancelAnimationFrame(rafId);
  }, [visible, shouldAnimate, invalidate]);

  useFrame((_state, delta) => {
    if (!visible || !strip.current || !showCard) return;
    const elapsed = (performance.now() - started.current) / 1000;
    const moving = phase === "placing" || phase === "moving";
    const fraction = MathUtils.clamp((elapsed % 3.6) / 2.4, 0, 1);
    const eased = fraction * fraction * (3 - 2 * fraction);
    const origin = phase === "placing" ? -35 : 26.25 + previousPatch * 20;
    const destination = phase === "warming"
      ? 26.25 + previousPatch * 20
      : moving && sampleCount < 2 && !prefersReducedMotion()
        ? MathUtils.lerp(origin, target, eased)
        : target;
    const nextY = MathUtils.damp(strip.current.position.y, destination, 10, Math.min(delta, 0.1));
    strip.current.position.y = nextY;
    if (Math.abs(nextY - destination) > 0.08 && !shouldAnimate) {
      invalidate();
    }
  });

  const handleFacePress = useCallback((key: BoxKey) => {
    const accepted = onPress(key);
    if (accepted) keyPressRef.current?.(key);
    return accepted;
  }, [keyPressRef, onPress]);

  return (
    <group>
      <primitive object={model.housing} />
      <BoxOledMesh visible={!!visible} store={store} keyPressRef={keyPressRef} />
      <Html
        transform
        center
        distanceFactor={80}
        position={HTML_POSITION}
        zIndexRange={HTML_Z_INDEX}
        style={HTML_STYLE}
      >
        <LuminaBoxVirtualFace hideScreen enabled={enabled} labels={labels} onPress={handleFacePress} />
      </Html>
      <group ref={strip} position={[0, target, 0]} visible={showCard}>
        <primitive object={model.card} />
        {!bare && (
          <lineLoop position={[0, -26.25 - patch * 20, 1.65]} renderOrder={2}>
            <bufferGeometry>
              <bufferAttribute attach="attributes-position" args={[PATCH_OUTLINE, 3]} />
            </bufferGeometry>
            <lineBasicMaterial color="#fff5db" depthTest={false} />
          </lineLoop>
        )}
      </group>
    </group>
  );
});

export default function GuideModel({ onFailed, ...props }: GuideModelProps & { onFailed(): void }) {
  const [url, setUrl] = useState<string>();
  useEffect(() => {
    let active = true;
    const subscription = subscribeGuideModel();
    void subscription.promise.then(value => { if (active) setUrl(value); }, () => { if (active) onFailed(); });
    return () => { active = false; subscription.release(); };
  }, [onFailed]);
  return url ? <LoadedGuideModel {...props} url={url} /> : null;
}
