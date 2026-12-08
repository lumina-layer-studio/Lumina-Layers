export const BOX_LINK_TICK_MS = 1000;
const HANDSHAKE_MS = 5000;
const RELIABLE_SILENCE_MS = 6000;
const PANEL_BUSY_SILENCE_MS = 30000;
const PANEL_PROBE_GAP_MS = 2500;

/** Measure silence only while the browser can send probes and process replies. */
export class LuminaBoxLinkHealth {
  private lastTick = performance.now();
  private lastActivity = this.lastTick;
  private panelProbeAt = -Infinity;
  private panelWaitingSince: number | null = null;

  reset(now = performance.now()): void {
    this.lastTick = now;
    this.lastActivity = now;
    this.panelProbeAt = -Infinity;
    this.panelWaitingSince = null;
  }

  tick(hidden: boolean): number {
    const now = performance.now();
    if (hidden || now - this.lastTick >= 2 * BOX_LINK_TICK_MS) this.reset(now);
    this.lastTick = now;
    return now;
  }

  received(): void {
    this.lastActivity = performance.now();
    this.panelWaitingSince = null;
  }

  panelProbe(): void {
    const now = performance.now();
    if (now - this.panelProbeAt >= PANEL_PROBE_GAP_MS) this.panelWaitingSince = now;
    this.panelWaitingSince ??= now;
    this.panelProbeAt = now;
  }

  reliableExpired(now: number, handshaking: boolean): boolean {
    return now - this.lastActivity >= (handshaking ? HANDSHAKE_MS : RELIABLE_SILENCE_MS);
  }

  panelExpired(now: number, panel: { busy: boolean } | null): boolean {
    return this.panelWaitingSince !== null && now - this.panelProbeAt < PANEL_PROBE_GAP_MS
      && now - this.panelWaitingSince >= (panel?.busy ? PANEL_BUSY_SILENCE_MS : panel ? RELIABLE_SILENCE_MS : HANDSHAKE_MS);
  }
}
