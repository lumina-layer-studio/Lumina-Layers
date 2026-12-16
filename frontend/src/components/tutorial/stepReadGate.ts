/**
 * Minimum reading duration gate for mandatory first-run tutorial steps.
 * 首次启动强制新手引导每步最短阅读倒计时门禁常量与纯函数。
 */

/** Minimum reading time (seconds) before Next / Done unlocks on first run. 首次启动每步解锁“下一步/完成”前的最短阅读秒数。 */
export const TUTORIAL_STEP_MIN_READ_SECONDS = 5;

/** Minimum reading time in milliseconds. 最短阅读时长（毫秒）。 */
export const TUTORIAL_STEP_MIN_READ_MS = TUTORIAL_STEP_MIN_READ_SECONDS * 1000;

/** Polling granularity for smooth pause/resume countdown updates. 倒计时刷新步长（毫秒），支持暂停与恢复。 */
export const TUTORIAL_COUNTDOWN_TICK_MS = 100;

/**
 * Convert remaining reading milliseconds into whole countdown seconds.
 * 将剩余阅读毫秒数换算为展示用整秒数（大于 0 时向上取整，0 表示已解锁）。
 */
export function remainingReadSeconds(remainingMs: number): number {
  if (!Number.isFinite(remainingMs) || remainingMs <= 0) {
    return 0;
  }
  return Math.ceil(remainingMs / 1000);
}
