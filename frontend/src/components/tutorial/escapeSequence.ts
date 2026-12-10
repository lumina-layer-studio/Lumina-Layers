/**
 * Tracks consecutive Escape key presses used by returning users to exit
 * mandatory first-run onboarding without exposing an early skip affordance.
 * 追踪连续按 Esc 键的次数，供老用户在首次启动强制引导中直接跳过，不提前暴露跳过入口。
 */

/** Number of independent Escape presses required to trigger a skip. 触发跳过所需的独立按 Esc 次数。 */
export const ESCAPE_SKIP_REQUIRED_COUNT = 5;

/** Maximum gap in ms allowed between consecutive Escape presses. 连续两次按 Esc 允许的最大间隔（毫秒）。 */
export const ESCAPE_SKIP_MAX_GAP_MS = 1200;

const MODIFIER_KEYS: ReadonlySet<string> = new Set([
  "Shift",
  "Control",
  "Alt",
  "Meta",
]);

export interface EscapeSequenceKeyEvent {
  key: string;
  repeat: boolean;
  ctrlKey: boolean;
  altKey: boolean;
  metaKey: boolean;
  shiftKey: boolean;
}

export interface EscapeSequenceTrackerOptions {
  requiredCount?: number;
  maxGapMs?: number;
  now?: () => number;
}

export interface EscapeSequenceTracker {
  handleKeyDown: (event: EscapeSequenceKeyEvent) => boolean;
  reset: () => void;
}

/**
 * Create a stateful tracker that returns true on the Nth consecutive
 * non-repeated Escape press within the allowed interval.
 * 创建连续 Esc 追踪器：在允许时间间隔内连续按下指定次数的非长按 Esc 时返回 true。
 */
export function createEscapeSequenceTracker(
  options: EscapeSequenceTrackerOptions = {},
): EscapeSequenceTracker {
  const requiredCount = options.requiredCount ?? ESCAPE_SKIP_REQUIRED_COUNT;
  const maxGapMs = options.maxGapMs ?? ESCAPE_SKIP_MAX_GAP_MS;
  const now = options.now ?? (() => Date.now());

  let count = 0;
  let lastPressAt = 0;

  const reset = () => {
    count = 0;
    lastPressAt = 0;
  };

  const handleKeyDown = (event: EscapeSequenceKeyEvent): boolean => {
    // Ignore auto-repeated keydown events so holding Escape never satisfies the sequence.
    // 忽略长按产生的重复事件，防止按住 Esc 不放触发跳过。
    if (event.repeat) {
      return false;
    }

    if (event.key === "Escape") {
      if (event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) {
        reset();
        return false;
      }
      const timestamp = now();
      if (count > 0 && timestamp - lastPressAt > maxGapMs) {
        count = 0;
      }
      count += 1;
      lastPressAt = timestamp;
      if (count >= requiredCount) {
        reset();
        return true;
      }
      return false;
    }

    if (MODIFIER_KEYS.has(event.key)) {
      return false;
    }

    reset();
    return false;
  };

  return { handleKeyDown, reset };
}
