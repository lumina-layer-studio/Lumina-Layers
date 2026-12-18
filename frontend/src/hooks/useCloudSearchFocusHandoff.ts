import { useCallback, useEffect, useRef } from "react";
import type { RefObject } from "react";

export interface CloudSearchFocusHandoff {
  /**
   * Call synchronously inside the click/action handler that switches into the
   * cloud catalog so the trigger element and handoff token are captured before
   * React reuses DOM nodes or runs child effects on hot remount.
   */
  beginHandoff: (trigger?: Element | null) => void;
  /** Pass to `ResourceCatalogPanel`'s `onSearchInputReady`. */
  onSearchInputReady: (input: HTMLInputElement | null) => void;
}

/**
 * Coordinates focus handoff into a lazy-mounted cloud catalog searchbox.
 * Only takes focus when:
 *   1. The cloud catalog request is still active (user hasn't returned/closed/canceled), AND
 *   2. The user has not proactively moved focus to another control inside the dialog
 *      (e.g. clicking or Tabbing to "Back to local" / Close while the chunk was loading).
 *
 * Crucially, DOM node reuse of the clicked trigger button (e.g. "Browse public"
 * morphing into "Back to picker" at the same position) is NOT misclassified as
 * proactive focus movement, and hot remounts never lose the pending token to
 * child-before-parent effect ordering.
 */
export function useCloudSearchFocusHandoff(
  active: boolean,
  dialogRef: RefObject<HTMLElement | null>,
): CloudSearchFocusHandoff {
  const activeRef = useRef(active);
  const prevActiveRef = useRef(false);
  const requestTokenRef = useRef(0);
  const pendingTokenRef = useRef<number | null>(null);
  const userMovedFocusRef = useRef(false);
  const triggerElementRef = useRef<HTMLElement | null>(null);

  const startToken = useCallback((trigger?: Element | null) => {
    const token = requestTokenRef.current + 1;
    requestTokenRef.current = token;
    pendingTokenRef.current = token;
    userMovedFocusRef.current = false;
    const candidate =
      trigger !== undefined
        ? trigger
        : typeof document !== "undefined"
          ? document.activeElement
          : null;
    triggerElementRef.current = candidate instanceof HTMLElement ? candidate : null;
  }, []);

  // Synchronously open a handoff token on inactive -> active transitions if the
  // caller did not already call `beginHandoff`, so child effects on hot remount
  // always observe the active token before parent effects run.
  if (active && !prevActiveRef.current && pendingTokenRef.current === null) {
    startToken();
  } else if (!active && prevActiveRef.current) {
    pendingTokenRef.current = null;
    userMovedFocusRef.current = false;
    triggerElementRef.current = null;
  }
  activeRef.current = active;
  prevActiveRef.current = active;

  useEffect(() => {
    if (!active) {
      pendingTokenRef.current = null;
      userMovedFocusRef.current = false;
      triggerElementRef.current = null;
      return;
    }

    const token = requestTokenRef.current;

    const handleFocusIn = (event: FocusEvent) => {
      if (pendingTokenRef.current !== token) return;
      const target = event.target;
      const dialog = dialogRef.current;
      if (!(target instanceof HTMLElement) || !dialog || !dialog.contains(target)) {
        return;
      }
      if (target === dialog) return;
      if (target instanceof HTMLInputElement && target.type === "search") {
        pendingTokenRef.current = null;
        return;
      }
      userMovedFocusRef.current = true;
      pendingTokenRef.current = null;
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (pendingTokenRef.current !== token) return;
      if (event.key === "Tab") {
        userMovedFocusRef.current = true;
        pendingTokenRef.current = null;
      }
    };

    document.addEventListener("focusin", handleFocusIn, true);
    document.addEventListener("keydown", handleKeyDown, true);
    return () => {
      document.removeEventListener("focusin", handleFocusIn, true);
      document.removeEventListener("keydown", handleKeyDown, true);
      if (pendingTokenRef.current === token) {
        pendingTokenRef.current = null;
      }
    };
  }, [active, dialogRef]);

  const onSearchInputReady = useCallback(
    (input: HTMLInputElement | null) => {
      if (!input || !activeRef.current) return;
      const token = requestTokenRef.current;
      if (pendingTokenRef.current !== token || userMovedFocusRef.current) {
        return;
      }
      const dialog = dialogRef.current;
      const currentActive = document.activeElement;
      const focusMovedToAnotherDialogControl =
        currentActive instanceof HTMLElement &&
        currentActive !== document.body &&
        currentActive !== dialog &&
        currentActive !== input &&
        currentActive !== triggerElementRef.current &&
        Boolean(dialog?.contains(currentActive));

      if (focusMovedToAnotherDialogControl) {
        userMovedFocusRef.current = true;
        pendingTokenRef.current = null;
        return;
      }

      pendingTokenRef.current = null;
      input.focus();
    },
    [dialogRef],
  );

  return {
    beginHandoff: startToken,
    onSearchInputReady,
  };
}
