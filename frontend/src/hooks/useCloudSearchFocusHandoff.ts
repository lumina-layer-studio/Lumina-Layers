import { useCallback, useEffect, useRef } from "react";
import type { RefObject } from "react";

/**
 * Coordinates focus handoff into a lazy-mounted cloud catalog searchbox.
 * Only takes focus when:
 *   1. The cloud catalog request is still active (user hasn't returned/closed/canceled), AND
 *   2. The user has not proactively moved focus to another control inside the dialog
 *      (e.g. clicking or Tabbing to "Back to local" while the chunk was loading).
 */
export function useCloudSearchFocusHandoff(
  active: boolean,
  dialogRef: RefObject<HTMLElement | null>,
): (input: HTMLInputElement | null) => void {
  const activeRef = useRef(active);
  const requestTokenRef = useRef(0);
  const pendingTokenRef = useRef<number | null>(null);
  const userMovedFocusRef = useRef(false);

  activeRef.current = active;

  useEffect(() => {
    if (!active) {
      pendingTokenRef.current = null;
      userMovedFocusRef.current = false;
      return;
    }

    const token = requestTokenRef.current + 1;
    requestTokenRef.current = token;
    pendingTokenRef.current = token;
    userMovedFocusRef.current = false;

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

  return useCallback(
    (input: HTMLInputElement | null) => {
      if (!input || !activeRef.current) return;
      const token = requestTokenRef.current;
      if (pendingTokenRef.current !== token || userMovedFocusRef.current) {
        return;
      }
      const dialog = dialogRef.current;
      const currentActive = document.activeElement;
      const focusAlreadyOnAnotherDialogControl =
        currentActive instanceof HTMLElement &&
        currentActive !== document.body &&
        currentActive !== dialog &&
        currentActive !== input &&
        Boolean(dialog?.contains(currentActive));

      if (focusAlreadyOnAnotherDialogControl) {
        userMovedFocusRef.current = true;
        pendingTokenRef.current = null;
        return;
      }

      pendingTokenRef.current = null;
      input.focus();
    },
    [dialogRef],
  );
}
