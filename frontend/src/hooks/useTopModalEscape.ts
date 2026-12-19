import { useEffect, useRef } from "react";

interface TopModalEscapeEntry {
  id: symbol;
  mountedAt: number;
  priority: number;
  onEscape: (event: KeyboardEvent) => boolean | void;
}

const escapeStack: TopModalEscapeEntry[] = [];
const handledEvents = new WeakSet<Event>();
let listenersAttached = false;

function pickTopEntry(): TopModalEscapeEntry | null {
  let best: TopModalEscapeEntry | null = null;
  for (const entry of escapeStack) {
    if (!best || entry.priority >= best.priority) {
      best = entry;
    }
  }
  return best;
}

function handleGlobalEscape(event: KeyboardEvent): void {
  if (event.key !== "Escape" || event.defaultPrevented || handledEvents.has(event)) {
    return;
  }
  const top = pickTopEntry();
  if (!top) {
    return;
  }
  if (
    typeof event.timeStamp === "number" &&
    event.timeStamp > 0 &&
    event.timeStamp < top.mountedAt
  ) {
    return;
  }
  handledEvents.add(event);
  const result = top.onEscape(event);
  if (result === false) {
    handledEvents.delete(event);
    return;
  }
  event.preventDefault();
  event.stopPropagation();
  event.stopImmediatePropagation();
}

function syncGlobalListeners(): void {
  if (typeof window === "undefined" || typeof document === "undefined") {
    return;
  }
  if (escapeStack.length > 0 && !listenersAttached) {
    document.addEventListener("keydown", handleGlobalEscape);
    window.addEventListener("keydown", handleGlobalEscape);
    listenersAttached = true;
  } else if (escapeStack.length === 0 && listenersAttached) {
    document.removeEventListener("keydown", handleGlobalEscape);
    window.removeEventListener("keydown", handleGlobalEscape);
    listenersAttached = false;
  }
}

export interface UseTopModalEscapeOptions {
  /** Higher priority tiers win over lower tiers; equal tiers use LIFO open order. */
  priority?: number;
}

/**
 * Register a modal's Escape handler on the shared top-most modal stack.
 * Only the single top-most active modal receives an Escape keydown event,
 * preventing stacked modals from both closing on one keypress.
 */
export function useTopModalEscape(
  active: boolean,
  onEscape: (event: KeyboardEvent) => boolean | void,
  options?: UseTopModalEscapeOptions,
): void {
  const onEscapeRef = useRef(onEscape);
  onEscapeRef.current = onEscape;
  const priority = options?.priority ?? 0;

  useEffect(() => {
    if (!active) {
      return;
    }
    const id = Symbol("modal-escape");
    const entry: TopModalEscapeEntry = {
      id,
      mountedAt: typeof performance !== "undefined" ? performance.now() : 0,
      priority,
      onEscape: (event) => onEscapeRef.current(event),
    };
    escapeStack.push(entry);
    syncGlobalListeners();

    return () => {
      const index = escapeStack.findIndex((item) => item.id === id);
      if (index !== -1) {
        escapeStack.splice(index, 1);
      }
      syncGlobalListeners();
    };
  }, [active, priority]);
}
