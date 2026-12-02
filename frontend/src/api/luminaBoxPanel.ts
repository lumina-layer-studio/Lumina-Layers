export type BoxKey = "up" | "down" | "ok" | "back";
export type PanelCommand =
  | { type: "view"; id: number }
  | { type: "key"; id: number; key: BoxKey; boot: string; rev: number };
export interface PanelFrame {
  id: number;
  boot: string;
  rev: number;
  loc: number;
  busy: boolean;
  cal: number;
  result: "view" | "pressed" | "busy" | "stale";
  pixels: string;
  live_supported?: boolean;
  live?: BoxLiveSample;
}

export interface BoxLiveSample {
  seq: number;
  at: number;
  ready: boolean;
  lights: "reflect" | "transmit" | "mixed" | "off";
  xyz: [number, number, number];
  lux: number;
  reflectance_xyz: [number, number, number] | null;
}

function parseLiveSample(value: unknown): BoxLiveSample | undefined {
  if (!value || typeof value !== "object") return;
  const sample = value as Record<string, unknown>;
  const xyz = (v: unknown): v is [number, number, number] => Array.isArray(v) && v.length === 3
    && v.every((channel) => typeof channel === "number" && Number.isFinite(channel));
  if (!uint(sample.seq) || !uint(sample.at) || typeof sample.ready !== "boolean"
    || (sample.lights !== "reflect" && sample.lights !== "transmit" && sample.lights !== "mixed" && sample.lights !== "off")
    || !xyz(sample.xyz) || typeof sample.lux !== "number" || !Number.isFinite(sample.lux)
    || sample.reflectance_xyz !== null && (!xyz(sample.reflectance_xyz) || sample.reflectance_xyz.some((v) => v < 0))
    || sample.ready && (sample.lights !== "reflect" || !xyz(sample.reflectance_xyz))) return;
  return { seq: sample.seq, at: sample.at, ready: sample.ready, lights: sample.lights,
    xyz: sample.xyz, lux: sample.lux, reflectance_xyz: sample.reflectance_xyz };
}

let commandSequence = Math.floor(Math.random() * 0x7fffffff);
export const nextPanelCommandId = () => (commandSequence = (commandSequence + 1) >>> 0);

const uint = (v: unknown, max = 0xffffffff): v is number =>
  typeof v === "number" && Number.isInteger(v) && v >= 0 && v <= max;

export function parsePanelFrame(frame: Record<string, unknown>): PanelFrame | null {
  if (frame.version !== 1 || frame.type !== "frame" || !uint(frame.id) || !uint(frame.rev)
    || !uint(frame.loc, 65535) || !uint(frame.cal, 7) || typeof frame.busy !== "boolean"
    || typeof frame.boot !== "string" || !/^[0-9a-f]{12}-[0-9a-f]{8}$/.test(frame.boot)
    || (frame.result !== "view" && frame.result !== "pressed" && frame.result !== "busy" && frame.result !== "stale")
    || typeof frame.pixels !== "string" || !/^[a-f0-9]{2048}$/.test(frame.pixels)) return null;
  const live = parseLiveSample(frame.live);
  if ((frame.live_supported !== undefined && typeof frame.live_supported !== "boolean")
    || (frame.live != null && !live)) return null;
  return { id: frame.id, boot: frame.boot, rev: frame.rev, loc: frame.loc, busy: frame.busy,
    cal: frame.cal, result: frame.result, pixels: frame.pixels, live_supported: frame.live_supported, live };
}

/** SSD1306 page layout, eight vertical pixels per byte. */
export function drawBoxFrame(canvas: HTMLCanvasElement, hex: string): void {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const image = ctx.createImageData(128, 64);
  for (let page = 0; page < 8; page++) {
    for (let x = 0; x < 128; x++) {
      const offset = (page * 128 + x) * 2;
      const byte = parseInt(hex.slice(offset, offset + 2), 16);
      for (let bit = 0; bit < 8; bit++) {
        const pixel = ((page * 8 + bit) * 128 + x) * 4;
        const on = (byte & (1 << bit)) !== 0;
        image.data[pixel] = on ? 220 : 7;
        image.data[pixel + 1] = on ? 246 : 17;
        image.data[pixel + 2] = on ? 244 : 22;
        image.data[pixel + 3] = 255;
      }
    }
  }
  ctx.putImageData(image, 0, 0);
}
