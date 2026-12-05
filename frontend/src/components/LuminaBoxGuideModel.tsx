import { memo, useCallback, useEffect, useMemo, useRef } from "react";
import { useFrame, useThree } from "@react-three/fiber";
import { Html, useGLTF } from "@react-three/drei";
import { Color, Group, MathUtils, Mesh, MeshStandardMaterial } from "three";
import { BACKED_GRADIENT_THICKNESSES } from "../api/luminaBoxBackedGradient";
import { boxGuideCardKey } from "../api/luminaBoxGuidePlan";
import type { BoxKey } from "../api/luminaBoxPanel";
import { xyzPercentToSrgb } from "../utils/luminaBoxGuideProgress";
import type { SceneProps } from "./LuminaBoxGuideScene";
import LuminaBoxVirtualFace from "./LuminaBoxVirtualFace";
import BoxOledMesh from "./LuminaBoxOledMesh";

export const GUIDE_MODEL_URL = `${import.meta.env.BASE_URL}models/lumina-box-v04.glb`;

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
// Exact 8 physical side-notch Y positions (mm from 0.08 mm leading edge) from the 3MF strip.
const CARD_NOTCH_YS = [-20, -40, -60, -80, -100, -120, -140, -160] as const;
const CARD_ROTATION: [number, number, number] = [0, 0, -Math.PI / 2];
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
  labels: Record<BoxKey, string>;
}

const GuideModel = memo(function GuideModel({
  step,
  showCard,
  store,
  enabled,
  onPress,
  labels,
  visible,
  patchColors,
  materialColor,
}: GuideModelProps) {
  // Original v0.4 housing meshes and the 7-patch 3MF converted to Meshopt GLB.
  const { scene } = useGLTF(GUIDE_MODEL_URL, false, true);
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
  const activeCardKey = useRef<string | null>(null);
  const cardKey = showCard && step ? boxGuideCardKey(step) : null;
  const patch = Math.max(0, step?.patchIndex ?? 0);
  const bare = step?.target.sample_role === "bare_backing";
  const target = bare ? 86.5 : 26.25 + patch * 20;
  const sampleHex = COLORS[step?.target.material_symbol ?? "W"] ?? COLORS.W;
  const baseHex = COLORS[step?.target.backing ?? "K"] ?? COLORS.K;

  const liveColorRef = useRef<string | null>(null);

  const applyCardColors = useCallback((liveCss: string | null) => {
    const symbol = step?.target.material_symbol ?? "W";
    const inferredSample = symbol === "material" ? (materialColor ?? liveCss ?? sampleHex) : sampleHex;
    SCRATCH_BASE.set(baseHex);
    SCRATCH_SAMPLE.set(inferredSample);
    model.card.traverse((object) => {
      if (!(object instanceof Mesh)) return;
      const material = object.material as MeshStandardMaterial;
      const index = Number(object.name.replace("card_patch_", ""));
      const thickness = BACKED_GRADIENT_THICKNESSES[index] ?? 0.08;
      const coverage = symbol === "K" ? 1 : 1 - Math.exp(-thickness * 2.5);
      if (bare) {
        if (liveCss && symbol !== "K") {
          material.color.set(liveCss);
        } else {
          material.color.set(sampleHex);
        }
      } else if (object.name === "card_backing") {
        material.color.copy(SCRATCH_BASE);
      } else {
        const savedCss = patchColors?.[index];
        if (savedCss) {
          material.color.set(savedCss);
        } else if (index === patch && liveCss && symbol !== "K") {
          material.color.set(liveCss);
        } else {
          material.color.copy(SCRATCH_BASE).lerp(SCRATCH_SAMPLE, coverage);
        }
      }
      material.needsUpdate = true;
    });
    invalidate();
  }, [model, bare, sampleHex, baseHex, step?.target.material_symbol, patch, patchColors, materialColor, invalidate]);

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
    applyCardColors(liveColorRef.current);
  }, [model, showCard, applyCardColors]);

  useEffect(() => {
    if (!showCard || !visible || !store) {
      liveColorRef.current = null;
      return;
    }
    const readLiveCss = (): string | null => {
      const state = store.getState();
      if (state.status !== "connected") return null;
      const xyz = state.panelFrame?.live?.reflectance_xyz;
      if (!xyz || xyz.length !== 3 || !xyz.every((value) => Number.isFinite(value))) return null;
      if (Math.max(xyz[0], xyz[1], xyz[2]) < 1.5) return null;
      return xyzPercentToSrgb(xyz);
    };

    let lastPaint = 0;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const syncNow = () => {
      const next = readLiveCss();
      if (next === liveColorRef.current) return;
      liveColorRef.current = next;
      lastPaint = Date.now();
      applyCardColors(next);
    };

    syncNow();
    const unsubscribe = store.subscribe(() => {
      const next = readLiveCss();
      if (next === liveColorRef.current) return;
      const elapsed = Date.now() - lastPaint;
      if (elapsed >= 120) {
        if (timer) { clearTimeout(timer); timer = null; }
        syncNow();
      } else if (!timer) {
        timer = setTimeout(() => {
          timer = null;
          syncNow();
        }, 120 - elapsed);
      }
    });

    return () => {
      unsubscribe();
      if (timer) clearTimeout(timer);
    };
  }, [showCard, visible, store, applyCardColors]);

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

  // Slide in from outside only once per card; advance smoothly between patches on the same card without re-entering.
  useEffect(() => {
    if (!cardKey) {
      activeCardKey.current = null;
      return;
    }
    const isNewCard = activeCardKey.current !== cardKey;
    activeCardKey.current = cardKey;
    if (strip.current) {
      if (prefersReducedMotion()) {
        strip.current.position.y = target;
      } else if (isNewCard) {
        strip.current.position.y = -35;
      }
    }
    invalidate();
  }, [cardKey, target, invalidate]);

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

  useFrame((_state, delta) => {
    if (!visible || !strip.current || !showCard) return;
    if (prefersReducedMotion()) {
      if (strip.current.position.y !== target) {
        strip.current.position.y = target;
        invalidate();
      }
      return;
    }
    const nextY = MathUtils.damp(strip.current.position.y, target, 8, Math.min(delta, 0.05));
    if (Math.abs(nextY - target) <= 0.08) {
      if (strip.current.position.y !== target) {
        strip.current.position.y = target;
        invalidate();
      }
      return;
    }
    strip.current.position.y = nextY;
    invalidate();
  });

  const handleFacePress = useCallback((key: BoxKey) => onPress(key), [onPress]);
  const activeNotchIndex = !bare && patch > 0 ? patch - 1 : -1;

  return (
    <group rotation={CARD_ROTATION}>
      <primitive object={model.housing} />
      <BoxOledMesh visible={!!visible} store={store} />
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
      {showCard && !bare && (
        /* Exit-wall alignment reference tick at y = +26.25 mm (matches leading edge on patch 1 and notches 1..6 on patches 2..7). */
        <mesh position={[12.2, 26.25, 1.68]} renderOrder={4}>
          <planeGeometry args={[2.2, 1.1]} />
          <meshBasicMaterial color="#38bdf8" depthTest={false} toneMapped={false} />
        </mesh>
      )}
      <group ref={strip} visible={showCard}>
        <primitive object={model.card} />
        {!bare && (
          <>
            <lineLoop position={[0, -26.25 - patch * 20, 1.65]} renderOrder={2}>
              <bufferGeometry>
                <bufferAttribute attach="attributes-position" args={[PATCH_OUTLINE, 3]} />
              </bufferGeometry>
              <lineBasicMaterial color="#fff5db" depthTest={false} />
            </lineLoop>
            {/* Leading 0.08 mm edge indicator (aligned flush with exit wall on patch 1). */}
            <mesh position={[0, -0.5, 1.62]} renderOrder={3}>
              <planeGeometry args={[16, 0.9]} />
              <meshBasicMaterial color={patch === 0 ? "#38bdf8" : "#94a3b8"} depthTest={false} toneMapped={false} />
            </mesh>
            {/* High-contrast markers at all 8 physical side notches so notch-to-exit alignment is unmistakably visible. */}
            {CARD_NOTCH_YS.map((notchY, idx) => (
              <mesh key={notchY} position={[10.55, notchY, 1.62]} renderOrder={3}>
                <planeGeometry args={[1.9, idx === activeNotchIndex ? 1.2 : 0.85]} />
                <meshBasicMaterial
                  color={idx === activeNotchIndex ? "#38bdf8" : "#cbd5e1"}
                  depthTest={false}
                  toneMapped={false}
                />
              </mesh>
            ))}
          </>
        )}
      </group>
    </group>
  );
});

export default GuideModel;
