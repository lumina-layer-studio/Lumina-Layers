import CloseButton from "./ui/CloseButton";
import { useCallback, useEffect, useRef, type JSX } from "react";
import { createPortal } from "react-dom";

import { useI18n } from "../i18n/context";
import type { ErrorTicketPromptInfo } from "../stores/errorTicketPromptStore";
import Button from "./ui/Button";
import { ghostControlClass } from "./ui/panelPrimitives";

/** Longest error message shown inside the prompt card. */
const MAX_PREVIEW_MESSAGE_LENGTH = 160;
const WORD_BOUNDARY_LOOKBACK = 28;

function truncateMessage(message: string): string {
  const normalized = message.trim();
  if (normalized.length <= MAX_PREVIEW_MESSAGE_LENGTH) {
    return normalized;
  }
  const head = normalized.slice(0, MAX_PREVIEW_MESSAGE_LENGTH);
  const lastSpace = head.lastIndexOf(" ");
  const clipped =
    lastSpace >= MAX_PREVIEW_MESSAGE_LENGTH - WORD_BOUNDARY_LOOKBACK
      ? head.slice(0, lastSpace).trimEnd()
      : head;
  return `${clipped}…`;
}

interface ErrorTicketPromptProps {
  info: ErrorTicketPromptInfo | null;
  localOnly?: boolean;
  onReport: () => void;
  onDismiss: () => void;
  onSuppress: () => void;
}

/**
 * Non-blocking card in the bottom-right corner asking whether to submit a
 * bug-report ticket for the error that just happened.
 * 右下角的非阻塞提示卡片，询问是否为刚刚发生的错误提交工单。
 */
export function ErrorTicketPrompt({
  info,
  localOnly,
  onReport,
  onDismiss,
  onSuppress,
}: ErrorTicketPromptProps): JSX.Element | null {
  const { t } = useI18n();
  const cardRef = useRef<HTMLDivElement | null>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    if (!info || typeof document === "undefined") {
      previousFocusRef.current = null;
      return;
    }
    const active = document.activeElement;
    previousFocusRef.current =
      active instanceof HTMLElement &&
      active !== document.body &&
      active !== document.documentElement
        ? active
        : null;
  }, [info]);

  const restoreFocusAfterClose = useCallback((): void => {
    if (typeof document === "undefined") return;
    const savedTarget = previousFocusRef.current;
    const shouldRestore = (): boolean => {
      const active = document.activeElement;
      return (
        active === null ||
        active === document.body ||
        active === document.documentElement ||
        Boolean(cardRef.current?.contains(active))
      );
    };
    const resolveTarget = (): HTMLElement | null => {
      if (
        savedTarget &&
        savedTarget.isConnected &&
        !savedTarget.hasAttribute("disabled") &&
        savedTarget.getAttribute("aria-disabled") !== "true"
      ) {
        return savedTarget;
      }
      return document.querySelector<HTMLElement>(
        '[data-tutorial="preview-button"] button:not(:disabled), #root button:not(:disabled), button:not(:disabled)',
      );
    };
    const applyFocus = (): void => {
      if (!shouldRestore()) return;
      resolveTarget()?.focus({ preventScroll: true });
    };
    applyFocus();
    if (typeof window !== "undefined" && typeof window.requestAnimationFrame === "function") {
      window.requestAnimationFrame(applyFocus);
    }
  }, []);

  const handleDismiss = useCallback((): void => {
    onDismiss();
    restoreFocusAfterClose();
  }, [onDismiss, restoreFocusAfterClose]);

  const handleSuppress = useCallback((): void => {
    onSuppress();
    restoreFocusAfterClose();
  }, [onSuppress, restoreFocusAfterClose]);

  useEffect(() => {
    if (!info || typeof window === "undefined") return;
    // Capture Escape when focus is inside the card before document-level
    // tooltip/popover handlers (e.g. Floating UI) can swallow propagation.
    const handleCaptureKeyDown = (event: KeyboardEvent): void => {
      if (
        event.key === "Escape" &&
        !event.defaultPrevented &&
        event.target instanceof Node &&
        cardRef.current?.contains(event.target)
      ) {
        event.preventDefault();
        event.stopPropagation();
        handleDismiss();
      }
    };
    const handleBubbleKeyDown = (event: KeyboardEvent): void => {
      if (event.key === "Escape" && !event.defaultPrevented) {
        event.stopPropagation();
        handleDismiss();
      }
    };
    window.addEventListener("keydown", handleCaptureKeyDown, true);
    window.addEventListener("keydown", handleBubbleKeyDown);
    return () => {
      window.removeEventListener("keydown", handleCaptureKeyDown, true);
      window.removeEventListener("keydown", handleBubbleKeyDown);
    };
  }, [info, handleDismiss]);

  if (!info || typeof document === "undefined") return null;

  const displayMessage = truncateMessage(info.message);

  return createPortal(
    <div
      ref={cardRef}
      role="alertdialog"
      aria-live="assertive"
      aria-labelledby="error-ticket-prompt-title"
      aria-describedby="error-ticket-prompt-body"
      data-testid="error-ticket-prompt"
      className="fixed bottom-4 right-4 z-[9998] w-[calc(100vw-2rem)] max-w-sm rounded-2xl border border-[var(--surface-card-outline)] bg-[var(--surface-panel-strong)] p-4"
    >
      <div className="flex items-start justify-between gap-3">
        <h2
          id="error-ticket-prompt-title"
          className="text-[15px] font-semibold leading-5 text-slate-900 dark:text-slate-50"
        >
          {t("error_ticket_prompt_title")}
        </h2>
        <CloseButton
          label={t("error_ticket_prompt_close")}
          onClick={handleDismiss}
          data-testid="error-ticket-prompt-close"
        />
      </div>
      <div
        data-tone="error"
        className="status-banner mt-2.5 flex min-w-0 flex-col gap-1 py-2 px-3"
      >
        <p
          data-testid="error-ticket-prompt-message"
          className="min-w-0 break-words [overflow-wrap:anywhere] font-mono text-xs leading-5 text-[var(--error-fg)]"
        >
          {info.statusCode != null ? `HTTP ${info.statusCode} · ` : ""}
          {displayMessage}
        </p>
        {info.requestId && !displayMessage.includes(info.requestId) && (
          <span
            data-testid="error-ticket-prompt-request-id"
            className="min-w-0 break-words [overflow-wrap:anywhere] font-mono text-[11px] text-slate-700 dark:text-slate-200"
          >
            {t("error_ticket_preset_request_id_label")}: {info.requestId}
          </span>
        )}
      </div>
      <p
        id="error-ticket-prompt-body"
        className="mt-2.5 text-xs leading-5 text-slate-600 dark:text-slate-300"
      >
        {t(localOnly ? "error_ticket_prompt_local" : "error_ticket_prompt_body")}
      </p>
      <div className="mt-3 flex flex-wrap items-center justify-end gap-2">
        <button
          type="button"
          data-testid="error-ticket-prompt-suppress"
          className={`${ghostControlClass} mr-auto rounded-md px-2 py-1 text-xs text-slate-500 dark:text-slate-400`}
          onClick={handleSuppress}
        >
          {t("error_ticket_prompt_suppress")}
        </button>
        <Button
          label={t("error_ticket_prompt_dismiss")}
          variant="secondary"
          size="sm"
          onClick={handleDismiss}
        />
        <Button
          label={t(localOnly ? "bug_report_button_label" : "error_ticket_prompt_submit")}
          size="sm"
          onClick={onReport}
          variant="primary"
        />
      </div>
    </div>,
    document.body,
  );
}
