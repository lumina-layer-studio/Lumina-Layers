import { BACKED_GRADIENT_THICKNESSES } from "./luminaBoxBackedGradient";
import { nextPanelCommandId, type BoxKey, type PanelFrame } from "./luminaBoxPanel";
import type { LuminaBoxMeasurement } from "./luminaBoxSerial";
import type { createLuminaBoxSerialStore } from "../stores/luminaBoxSerialStore";
export function boxGuideDelay(milliseconds: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const abort = () => { clearTimeout(timer); reject(new DOMException("Aborted", "AbortError")); };
    const timer = setTimeout(() => { signal.removeEventListener("abort", abort); resolve(); }, milliseconds);
    if (signal.aborted) abort();
    else signal.addEventListener("abort", abort, { once: true });
  });
}

type GuideStore = ReturnType<typeof createLuminaBoxSerialStore>;
const PANEL_REPLY_MS = 4500;

/** Control the verified firmware menus through USB, preserving calibration. */
export class BoxGuideReader {
  private boot: string | null = null;
  constructor(private readonly store: GuideStore) {}

  private waitFor<T>(read: () => T | null, signal: AbortSignal, timeout: number): Promise<T> {
    return new Promise((resolve, reject) => {
      let unsubscribe = () => {};
      const finish = (value: T | null, error?: Error) => {
        clearTimeout(timer);
        unsubscribe();
        signal.removeEventListener("abort", abort);
        if (error) reject(error);
        else resolve(value as T);
      };
      const abort = () => finish(null, new DOMException("Aborted", "AbortError"));
      const timer = setTimeout(() => finish(null, new Error("box_guide_usb_timeout")), timeout);
      const check = () => {
        if (this.store.getState().status !== "connected") finish(null, new Error("box_guide_disconnected"));
        else { const value = read(); if (value !== null) finish(value); }
      };
      unsubscribe = this.store.subscribe(check);
      signal.addEventListener("abort", abort, { once: true });
      if (signal.aborted) abort();
      else check();
    });
  }

  async view(signal: AbortSignal): Promise<PanelFrame> {
    if (signal.aborted) throw new DOMException("Aborted", "AbortError");
    const id = nextPanelCommandId();
    if (!this.store.getState().sendPanel({ type: "view", id })) throw new Error("box_guide_disconnected");
    const frame = await this.waitFor(() => {
      const candidate = this.store.getState().panelFrame;
      return candidate?.id === id ? candidate : null;
    }, signal, PANEL_REPLY_MS);
    if (this.boot && frame.boot !== this.boot) throw new Error("box_guide_restarted");
    this.boot = frame.boot;
    return frame;
  }

  /** Reuse the firmware's existing 500 ms Manual sampler and reflection lamp. */
  async startLive(signal: AbortSignal): Promise<boolean> {
    let frame = await this.until((candidate) => !candidate.busy, signal);
    if (!frame.live_supported) return false;
    if (frame.loc >>> 8 === 12 && frame.live?.lights === "reflect") return true;
    for (let attempt = 0; frame.loc >>> 8 !== 1 && attempt < 3; attempt++) {
      if (![2, 3, 4, 5, 6, 7, 12, 13].includes(frame.loc >>> 8)) throw new Error("box_guide_wrong_menu");
      const origin = frame.loc;
      await this.press("back", frame, signal);
      frame = await this.until((candidate) => !candidate.busy && candidate.loc !== origin, signal);
    }
    if (frame.loc >>> 8 !== 1) throw new Error("box_guide_wrong_menu");
    for (let attempt = 0; frame.loc !== 0x103 && attempt < 8; attempt++) {
      const destination = frame.loc + (frame.loc < 0x103 ? 1 : -1);
      await this.press(frame.loc < 0x103 ? "down" : "up", frame, signal);
      frame = await this.until((candidate) => candidate.loc === destination, signal);
    }
    await this.press("ok", frame, signal);
    frame = await this.until((candidate) => candidate.loc === 0x0c00, signal);
    await this.press("down", frame, signal);
    frame = await this.until((candidate) => candidate.loc === 0x0c01, signal);
    await this.press("ok", frame, signal);
    await this.until((candidate) => candidate.live?.lights === "reflect", signal);
    return true;
  }

  private async press(key: BoxKey, frame: PanelFrame, signal: AbortSignal): Promise<void> {
    if (signal.aborted) throw new DOMException("Aborted", "AbortError");
    if (frame.busy) throw new Error("box_guide_device_busy");
    const id = nextPanelCommandId();
    if (!this.store.getState().sendPanel({ type: "key", id, key, boot: frame.boot, rev: frame.rev })) {
      throw new Error("box_guide_disconnected");
    }
    const reply = await this.waitFor(() => {
      const candidate = this.store.getState().panelFrame;
      return candidate?.id === id ? candidate : null;
    }, signal, PANEL_REPLY_MS);
    if (reply.boot !== this.boot) throw new Error("box_guide_restarted");
    if (reply.result !== "pressed") throw new Error("box_guide_controls_changed");
    await boxGuideDelay(180, signal);
  }

  private async until(test: (frame: PanelFrame) => boolean, signal: AbortSignal): Promise<PanelFrame> {
    const deadline = Date.now() + 15_000;
    while (Date.now() < deadline) {
      const frame = await this.view(signal);
      if (test(frame)) return frame;
      await boxGuideDelay(180, signal);
    }
    throw new Error("box_guide_usb_timeout");
  }

  async measure(patchIndex: number, signal: AbortSignal): Promise<LuminaBoxMeasurement> {
    const slot = patchIndex < 0 ? 6 : patchIndex;
    if (!Number.isInteger(slot) || slot < 0 || slot >= BACKED_GRADIENT_THICKNESSES.length) {
      throw new Error("box_guide_invalid_target");
    }
    let frame = await this.until((candidate) => !candidate.busy, signal);
    if ((frame.cal & 3) !== 3) throw new Error("box_guide_calibration_required");
    for (let attempt = 0; frame.loc >>> 8 !== 1 && attempt < 3; attempt++) {
      if (![2, 3, 4, 5, 6, 7, 12, 13].includes(frame.loc >>> 8)) throw new Error("box_guide_wrong_menu");
      const origin = frame.loc;
      await this.press("back", frame, signal);
      frame = await this.until((candidate) => !candidate.busy && candidate.loc !== origin, signal);
    }
    if (frame.loc >>> 8 !== 1) throw new Error("box_guide_wrong_menu");
    for (let attempt = 0; frame.loc !== 0x101 && attempt < 8; attempt++) {
      if (frame.loc < 0x100 || frame.loc > 0x106) throw new Error("box_guide_wrong_menu");
      const destination = frame.loc + (frame.loc < 0x101 ? 1 : -1);
      await this.press(frame.loc < 0x101 ? "down" : "up", frame, signal);
      frame = await this.until((candidate) => candidate.loc === destination, signal);
    }
    if (frame.loc !== 0x101) throw new Error("box_guide_wrong_menu");
    await this.press("ok", frame, signal);
    frame = await this.until((candidate) => candidate.loc >>> 8 === 2, signal);
    for (let attempt = 0; frame.loc !== 0x200 + slot && attempt < 8; attempt++) {
      if (frame.loc < 0x200 || frame.loc > 0x206) throw new Error("box_guide_wrong_menu");
      const destination = frame.loc + (frame.loc < 0x200 + slot ? 1 : -1);
      await this.press(frame.loc < 0x200 + slot ? "down" : "up", frame, signal);
      frame = await this.until((candidate) => candidate.loc === destination, signal);
    }
    if (frame.loc !== 0x200 + slot) throw new Error("box_guide_wrong_menu");
    const previous = this.store.getState().lastMeasurement?.measurement_id;
    await this.press("ok", frame, signal);
    await this.until(() => {
      const measurement = this.store.getState().lastMeasurement;
      return !!measurement && measurement.measurement_id !== previous;
    }, signal);
    const result = this.store.getState().lastMeasurement!;
    if (!result.measurement_id.startsWith(this.boot + "-") || result.mode !== "reflect"
      || result.thickness_schedule_id !== "backed_gradient_7/v1"
      || Math.abs(result.thickness_mm - BACKED_GRADIENT_THICKNESSES[slot]) > 0.00001) {
      throw new Error("box_guide_wrong_measurement");
    }
    await boxGuideDelay(100, signal);
    await this.view(signal);
    return result;
  }
}
