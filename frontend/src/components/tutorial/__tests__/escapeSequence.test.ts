import { describe, expect, it } from "vitest";
import {
  createEscapeSequenceTracker,
  ESCAPE_SKIP_MAX_GAP_MS,
  ESCAPE_SKIP_REQUIRED_COUNT,
} from "../escapeSequence";

function keyEvent(
  key: string,
  overrides: Partial<{
    repeat: boolean;
    ctrlKey: boolean;
    altKey: boolean;
    metaKey: boolean;
    shiftKey: boolean;
  }> = {},
) {
  return {
    key,
    repeat: false,
    ctrlKey: false,
    altKey: false,
    metaKey: false,
    shiftKey: false,
    ...overrides,
  };
}

describe("createEscapeSequenceTracker", () => {
  it("triggers only on the 5th consecutive independent Escape within the gap window", () => {
    let now = 1000;
    const tracker = createEscapeSequenceTracker({ now: () => now });

    for (let i = 1; i < ESCAPE_SKIP_REQUIRED_COUNT; i += 1) {
      expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(false);
      now += 250;
    }
    expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(true);

    // Resets after triggering so a 6th press starts a fresh count.
    now += 100;
    expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(false);
  });

  it("ignores repeated Escape keydowns from holding the key", () => {
    let now = 1000;
    const tracker = createEscapeSequenceTracker({ now: () => now });

    expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(false);
    for (let i = 0; i < 10; i += 1) {
      now += 50;
      expect(tracker.handleKeyDown(keyEvent("Escape", { repeat: true }))).toBe(false);
    }

    // Still needs 4 more independent presses.
    for (let i = 0; i < 3; i += 1) {
      now += 100;
      expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(false);
    }
    now += 100;
    expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(true);
  });

  it("resets the sequence when the gap exceeds the maximum interval", () => {
    let now = 1000;
    const tracker = createEscapeSequenceTracker({ now: () => now });

    for (let i = 0; i < 4; i += 1) {
      expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(false);
      now += 200;
    }

    now += ESCAPE_SKIP_MAX_GAP_MS + 1;
    // Count resets and this press becomes press #1, not #5.
    expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(false);
    for (let i = 0; i < 3; i += 1) {
      now += 150;
      expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(false);
    }
    now += 150;
    expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(true);
  });

  it("resets immediately when any non-modifier key is pressed in between", () => {
    let now = 1000;
    const tracker = createEscapeSequenceTracker({ now: () => now });

    for (let i = 0; i < 4; i += 1) {
      expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(false);
      now += 100;
    }

    expect(tracker.handleKeyDown(keyEvent("a"))).toBe(false);
    now += 100;
    expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(false);
  });

  it("does not reset on standalone modifier keys, but rejects modified Escape chords", () => {
    let now = 1000;
    const tracker = createEscapeSequenceTracker({ now: () => now });

    expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(false);
    now += 100;
    expect(tracker.handleKeyDown(keyEvent("Shift"))).toBe(false);
    now += 100;
    expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(false);
    now += 100;
    expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(false);
    now += 100;
    expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(false);
    now += 100;
    expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(true);

    // Modified Escape (e.g. Ctrl+Escape) resets the sequence instead of counting.
    now += 100;
    expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(false);
    now += 100;
    expect(tracker.handleKeyDown(keyEvent("Escape", { ctrlKey: true }))).toBe(false);
    for (let i = 0; i < 4; i += 1) {
      now += 100;
      expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(false);
    }
    now += 100;
    expect(tracker.handleKeyDown(keyEvent("Escape"))).toBe(true);
  });
});
