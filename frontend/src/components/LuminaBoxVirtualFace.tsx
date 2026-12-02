import { memo, useCallback, useRef } from "react";
import type { BoxKey } from "../api/luminaBoxPanel";
import type { BoxPanelSerialStore } from "../hooks/useLuminaBoxPanelController";
import { useLuminaBoxOled } from "../hooks/useLuminaBoxOled";
import { useI18n } from "../i18n/context";
import { OLED_CANVAS_HEIGHT, OLED_CANVAS_WIDTH } from "../utils/luminaBoxOledRenderer";
import "./luminaBoxGuidedCapture.css";

export interface VirtualBoxControls {
  store?: BoxPanelSerialStore;
  enabled: boolean;
  onPress: (key: BoxKey) => boolean;
  labels?: Partial<Record<BoxKey, string>>;
  hideScreen?: boolean;
  visible?: boolean;
}

const keys: { key: BoxKey; glyph: string; style: { left: number; top: number } }[] = [
  { key: "up", glyph: "↑", style: { left: 43, top: 18 } },
  { key: "ok", glyph: "✓", style: { left: 153, top: 18 } },
  { key: "down", glyph: "↓", style: { left: 43, top: 178 } },
  { key: "back", glyph: "↶", style: { left: 153, top: 178 } },
];

const LuminaBoxVirtualFace = memo(function LuminaBoxVirtualFace({
  store, enabled, onPress, labels, hideScreen = false, visible = true,
}: VirtualBoxControls) {
  const { t } = useI18n();
  const canvas = useRef<HTMLCanvasElement>(null);
  const surface = useCallback(() => canvas.current, []);
  const feedback = useLuminaBoxOled(store, visible && !hideScreen, surface);
  const handleKeyClick = (key: BoxKey) => {
    if (onPress(key)) feedback.current?.(key);
  };
  return (
    <div className="box-virtual-face" data-testid="box-virtual-face">
      {!hideScreen && (
        <canvas
          className="box-virtual-oled box-virtual-oled-hd"
          ref={canvas}
          width={OLED_CANVAS_WIDTH}
          height={OLED_CANVAS_HEIGHT}
          aria-label={t("box_remote_screen")}
          data-screen-mode="simulated"
        />
      )}
      {keys.map(({ key, glyph, style }) => {
        const label = labels?.[key] ?? t("box_remote_" + key);
        return (
          <button
            key={key}
            type="button"
            data-panel-key={key}
            className="box-virtual-key"
            style={style}
            disabled={!enabled}
            onPointerDown={(event) => event.stopPropagation()}
            onClick={() => handleKeyClick(key)}
            aria-label={label}
            title={label}
          >
            <span aria-hidden="true">{glyph}</span>
          </button>
        );
      })}
    </div>
  );
});

export default LuminaBoxVirtualFace;
