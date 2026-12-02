import { useCallback, useEffect, useMemo, type MutableRefObject } from "react";
import { useThree } from "@react-three/fiber";
import { CanvasTexture, ClampToEdgeWrapping, LinearFilter, LinearMipmapLinearFilter, SRGBColorSpace } from "three";
import type { BoxPanelSerialStore } from "../hooks/useLuminaBoxPanelController";
import type { BoxKey } from "../api/luminaBoxPanel";
import { useLuminaBoxOled } from "../hooks/useLuminaBoxOled";
import { OLED_CANVAS_WIDTH, OLED_CANVAS_HEIGHT } from "../utils/luminaBoxOledRenderer";

interface Props { store?: BoxPanelSerialStore; visible: boolean; keyPressRef: MutableRefObject<((key: BoxKey) => void) | null> }
export default function BoxOledMesh({ store, visible, keyPressRef }: Props) {
  const gl = useThree((state) => state.gl);
  const invalidate = useThree((state) => state.invalidate);

  const screen = useMemo(() => {
    const canvas = document.createElement("canvas");
    canvas.width = OLED_CANVAS_WIDTH;
    canvas.height = OLED_CANVAS_HEIGHT;
    const texture = new CanvasTexture(canvas);
    texture.colorSpace = SRGBColorSpace;
    texture.wrapS = ClampToEdgeWrapping;
    texture.wrapT = ClampToEdgeWrapping;
    texture.generateMipmaps = true;
    texture.minFilter = LinearMipmapLinearFilter;
    texture.magFilter = LinearFilter;
    const maxAnisotropy = typeof gl.capabilities?.getMaxAnisotropy === "function"
      ? gl.capabilities.getMaxAnisotropy()
      : 1;
    texture.anisotropy = Math.max(1, Math.min(8, maxAnisotropy));
    return { canvas, texture };
  }, [gl]);

  const surface = useCallback(() => screen.canvas, [screen]);
  const painted = useCallback(() => { screen.texture.needsUpdate = true; invalidate(); }, [screen, invalidate]);
  const feedback = useLuminaBoxOled(store, visible, surface, painted);
  useEffect(() => {
    keyPressRef.current = key => feedback.current?.(key);
    return () => { keyPressRef.current = null; };
  }, [keyPressRef, feedback]);
  useEffect(() => () => screen.texture.dispose(), [screen]);

  return (
    <group position={[0, -1.5, 18.96]}>
      {/* Recessed matte OLED bezel */}
      <mesh position={[0, 0, 0]} renderOrder={2}>
        <planeGeometry args={[24.8, 12.8]} />
        <meshBasicMaterial color="#0b151c" toneMapped={false} />
      </mesh>
      {/* 1:1 original WouoUI firmware screen rendered at 8x HiDPI (1024x512) */}
      <mesh position={[0, 0, 0.05]} renderOrder={3} name="simulated_oled_screen">
        <planeGeometry args={[24.0, 12.0]} />
        <meshBasicMaterial map={screen.texture} toneMapped={false} />
      </mesh>
    </group>
  );
}
