import type { PanelFrame } from "../api/luminaBoxPanel";
import type { LuminaBoxMeasurement } from "../api/luminaBoxSerial";

/** 8x HiDPI coordinate scale of the physical Lumina Box 128x64 OLED. */
const OLED_LOGICAL_WIDTH = 128;
const OLED_LOGICAL_HEIGHT = 64;
const OLED_SCALE = 8;
export const OLED_CANVAS_WIDTH = OLED_LOGICAL_WIDTH * OLED_SCALE; // 1024
export const OLED_CANVAS_HEIGHT = OLED_LOGICAL_HEIGHT * OLED_SCALE; // 512

const OLED_BG = "#071116";
const OLED_FG = "#dcf6f4";
const OLED_DIM = "#6fa8a6";
const OLED_MONO = '600 54px "JetBrains Mono", "Cascadia Mono", Consolas, ui-monospace, monospace';
const OLED_SMALL = '600 44px "JetBrains Mono", "Cascadia Mono", Consolas, ui-monospace, monospace';

export interface OledStatusSnapshot {
  kind: "offline" | "busy" | "live" | "measurement" | "ready" | "need_cal";
  headerLeft: string;
  headerRight: string;
  line1Left: string;
  line1Right: string;
  line2Left: string;
  line2Right: string;
  footerLeft: string;
  footerRight: string;
}

function fmt1(value: number | undefined, suffix = ""): string {
  if (value === undefined || !Number.isFinite(value)) return "—";
  return `${value.toFixed(1)}${suffix}`;
}

function calSummary(cal: number): string {
  const w = (cal & 1) !== 0 ? "W:OK" : "W:--";
  const k = (cal & 2) !== 0 ? "K:OK" : "K:--";
  return `${w} ${k}`;
}

function lampLabel(lights: "off" | "reflect" | "transmit" | "mixed" | undefined): string {
  if (lights === "reflect") return "L2 ON";
  if (lights === "transmit") return "L1 ON";
  if (lights === "mixed") return "L1+L2";
  return "LAMP OFF";
}

/** Derive a firmware-independent HiDPI status/telemetry view from live panel state. */
export function buildOledStatusSnapshot(
  frame: PanelFrame | null | undefined,
  lastMeasurement: LuminaBoxMeasurement | null | undefined,
  liveFresh: boolean,
): OledStatusSnapshot {
  if (!frame) {
    return {
      kind: "offline",
      headerLeft: "LUMINA BOX",
      headerRight: "OFFLINE",
      line1Left: "Connect USB",
      line1Right: "",
      line2Left: "Waiting for box...",
      line2Right: "",
      footerLeft: "W:-- K:--",
      footerRight: "",
    };
  }

  const cal = frame.cal ?? 0;
  const whiteOk = (cal & 1) !== 0;
  const blackOk = (cal & 2) !== 0;
  const footerLeft = calSummary(cal);

  if (frame.busy) {
    return {
      kind: "busy",
      headerLeft: "LUMINA BOX",
      headerRight: "BUSY",
      line1Left: "Measuring...",
      line1Right: "",
      line2Left: "Hold sample still",
      line2Right: "",
      footerLeft,
      footerRight: "SAMPLING",
    };
  }

  const live = liveFresh ? frame.live : undefined;
  if (live) {
    const refl = live.reflectance_xyz;
    const vals = refl ?? live.xyz;
    const unit = refl ? "%" : "";
    return {
      kind: "live",
      headerLeft: refl ? "LIVE R%" : "LIVE RAW",
      headerRight: lampLabel(live.lights),
      line1Left: `X ${fmt1(vals?.[0], unit)}`,
      line1Right: `Y ${fmt1(vals?.[1], unit)}`,
      line2Left: `Z ${fmt1(vals?.[2], unit)}`,
      line2Right: `L ${fmt1(live.lux)}`,
      footerLeft,
      footerRight: live.ready ? "READY" : "WAIT",
    };
  }

  const matched = lastMeasurement && lastMeasurement.measurement_id.startsWith(`${frame.boot}-`)
    ? lastMeasurement
    : null;
  if (matched) {
    const vals = matched.mode === "transmit" ? matched.transmittance_xyz : matched.reflectance_xyz;
    return {
      kind: "measurement",
      headerLeft: matched.mode === "transmit" ? "TRANS %" : "REFLECT %",
      headerRight: `${matched.thickness_mm.toFixed(2)}mm`,
      line1Left: `X ${fmt1(vals[0], "%")}`,
      line1Right: `Y ${fmt1(vals[1], "%")}`,
      line2Left: `Z ${fmt1(vals[2], "%")}`,
      line2Right: "",
      footerLeft,
      footerRight: "SAVED",
    };
  }

  if (!whiteOk || !blackOk) {
    const missing = !whiteOk && !blackOk ? "White & Black" : !whiteOk ? "White Cal" : "Black Cal";
    return {
      kind: "need_cal",
      headerLeft: "LUMINA BOX",
      headerRight: "CAL",
      line1Left: "Calibration needed",
      line1Right: "",
      line2Left: `Run ${missing}`,
      line2Right: "",
      footerLeft,
      footerRight: "ONLINE",
    };
  }

  return {
    kind: "ready",
    headerLeft: "LUMINA BOX",
    headerRight: "READY",
    line1Left: "Sensor online",
    line1Right: "",
    line2Left: "Ready to capture",
    line2Right: "",
    footerLeft,
    footerRight: "ONLINE",
  };
}

export function getOledStatusSignature(snapshot: OledStatusSnapshot): string {
  return [
    snapshot.kind,
    snapshot.headerLeft,
    snapshot.headerRight,
    snapshot.line1Left,
    snapshot.line1Right,
    snapshot.line2Left,
    snapshot.line2Right,
    snapshot.footerLeft,
    snapshot.footerRight,
  ].join("|");
}

function drawPill(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) {
  const radius = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + radius, y);
  ctx.lineTo(x + w - radius, y);
  ctx.quadraticCurveTo(x + w, y, x + w, y + radius);
  ctx.lineTo(x + w, y + h - radius);
  ctx.quadraticCurveTo(x + w, y + h, x + w - radius, y + h);
  ctx.lineTo(x + radius, y + h);
  ctx.quadraticCurveTo(x, y + h, x, y + h - radius);
  ctx.lineTo(x, y + radius);
  ctx.quadraticCurveTo(x, y, x + radius, y);
  ctx.closePath();
}

/** Paint crisp 8x HiDPI status & telemetry display onto a 1024x512 OLED canvas. */
export function renderSimulatedOled(canvas: HTMLCanvasElement, snapshot: OledStatusSnapshot) {
  if (canvas.width !== OLED_CANVAS_WIDTH || canvas.height !== OLED_CANVAS_HEIGHT) {
    canvas.width = OLED_CANVAS_WIDTH;
    canvas.height = OLED_CANVAS_HEIGHT;
  }
  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  const S = OLED_SCALE;
  ctx.save();
  ctx.fillStyle = OLED_BG;
  ctx.fillRect(0, 0, OLED_CANVAS_WIDTH, OLED_CANVAS_HEIGHT);

  // Header row
  ctx.font = OLED_SMALL;
  ctx.textBaseline = "middle";
  ctx.textAlign = "left";
  ctx.fillStyle = OLED_FG;
  ctx.fillText(snapshot.headerLeft, 4 * S, 7.5 * S);

  if (snapshot.headerRight) {
    const pillW = Math.max(26, snapshot.headerRight.length * 4.4 + 6);
    const pillX = OLED_LOGICAL_WIDTH - 4 - pillW;
    drawPill(ctx, pillX * S, 2 * S, pillW * S, 11 * S, 2 * S);
    ctx.fillStyle = snapshot.kind === "offline" ? OLED_DIM : OLED_FG;
    ctx.fill();
    ctx.textAlign = "center";
    ctx.fillStyle = OLED_BG;
    ctx.fillText(snapshot.headerRight, (pillX + pillW / 2) * S, 7.5 * S);
  }

  // Top divider
  ctx.fillStyle = OLED_DIM;
  ctx.fillRect(4 * S, 15.5 * S, (OLED_LOGICAL_WIDTH - 8) * S, 1 * S);

  // Main readout / status lines
  ctx.font = OLED_MONO;
  ctx.textAlign = "left";
  ctx.fillStyle = OLED_FG;
  ctx.fillText(snapshot.line1Left, 4 * S, 26 * S);
  if (snapshot.line1Right) ctx.fillText(snapshot.line1Right, 66 * S, 26 * S);
  ctx.fillText(snapshot.line2Left, 4 * S, 40 * S);
  if (snapshot.line2Right) ctx.fillText(snapshot.line2Right, 66 * S, 40 * S);

  // Bottom divider + calibration/status footer
  ctx.fillStyle = OLED_DIM;
  ctx.fillRect(4 * S, 49.5 * S, (OLED_LOGICAL_WIDTH - 8) * S, 1 * S);

  ctx.font = OLED_SMALL;
  ctx.fillStyle = OLED_DIM;
  ctx.textAlign = "left";
  ctx.fillText(snapshot.footerLeft, 4 * S, 57.5 * S);
  if (snapshot.footerRight) {
    ctx.textAlign = "right";
    ctx.fillStyle = OLED_FG;
    ctx.fillText(snapshot.footerRight, (OLED_LOGICAL_WIDTH - 4) * S, 57.5 * S);
  }

  ctx.restore();
}
