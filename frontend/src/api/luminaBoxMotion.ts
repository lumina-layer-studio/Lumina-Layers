import type { BoxLiveSample } from "./luminaBoxPanel";
export function boxGuideXYZStable(xyz: readonly (readonly number[])[]): boolean {
  return xyz.length >= 2 && [0, 1, 2].every((channel) => {
    const values = xyz.map((row) => row[channel]);
    const maximum = Math.max(...values);
    return values.every((value) => Number.isFinite(value) && value >= 0)
      && Math.max(...values) - Math.min(...values) <= Math.max(0.6, maximum * 0.015);
  });
}

export type BoxXYZ = [number, number, number];
export interface BoxLiveObservation extends BoxLiveSample { boot: string; receivedAt: number }
export type BoxMotionState = "waiting" | "moving" | "settling" | "ambiguous" | "ready";
export interface BoxStopState { state: BoxMotionState; count: number; values?: BoxXYZ }

/** Consume device samples before rendering or polling for the next capture action. */
export class BoxStopDetector {
  private samples: BoxLiveObservation[] = [];
  private last?: BoxLiveObservation;
  private confirmed = false;
  automatic = true;
  state: BoxStopState = { state: "waiting", count: 0 };
  constructor(private readonly reference?: BoxXYZ) {}

  private invalidate() {
    this.samples = [];
    this.state = { state: "waiting", count: 0 };
  }

  confirmPosition() { this.invalidate(); this.confirmed = true; }

  push(sample: BoxLiveObservation): BoxStopState | null {
    const previous = this.last;
    if (previous && sample.boot === previous.boot) {
      const delta = (sample.seq - previous.seq) >>> 0;
      if (delta === 0 || delta > 0x7fffffff) return null;
      const elapsed = (sample.at - previous.at) >>> 0;
      if (delta !== 1 || !elapsed || elapsed > 1500 || sample.receivedAt - previous.receivedAt > 1500) this.invalidate();
    } else this.invalidate();
    this.last = sample;
    const values = sample.reflectance_xyz;
    if (!sample.ready || !values) { this.invalidate(); return this.state; }
    if (this.samples.length && !boxGuideXYZStable([...this.samples.map((item) => item.reflectance_xyz!), values])) this.invalidate();
    this.samples.push(sample);
    // Retain the shortest window covering both the minimum sample count and dwell time.
    while (this.samples.length > 5 && ((sample.at - this.samples[1].at) >>> 0) >= 1800) this.samples.shift();
    const count = Math.min(5, this.samples.length);
    if (count < 5 || ((sample.at - this.samples[0].at) >>> 0) < 1800) {
      return this.state = { state: "settling", count };
    }
    const mean = [0, 1, 2].map((channel) => this.samples.reduce((sum, item) => sum + item.reflectance_xyz![channel], 0) / this.samples.length) as BoxXYZ;
    const different = !this.reference || this.reference.some((value, i) => Math.abs(mean[i] - value) > Math.max(0.8, value * 0.03));
    const ready = this.confirmed || (this.automatic && different && Math.max(...mean) >= 0.8);
    return this.state = { state: ready ? "ready" : "ambiguous", count, values: mean };
  }
}
